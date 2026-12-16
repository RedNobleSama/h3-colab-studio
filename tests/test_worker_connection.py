"""Exercise read retries and failure handling without ever contacting a real worker."""
import http.client
import io
import json
import socket
import ssl
import urllib.error
from unittest.mock import patch

from h3_studio import config, history, jobs
from h3_studio.comfy_client import COMFY, ComfyError, WorkerReadError
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import OTHER, SUCCESS, URL, job, queue


def response(payload):
    return io.BytesIO(json.dumps(payload).encode())


def tls():
    return urllib.error.URLError(ssl.SSLEOFError("private worker name"))


class ReadRetries(StudioTestCase):
    def setUp(self):
        super().setUp()
        for name in ("_open_worker", "time.sleep"):
            mock = patch("h3_studio.comfy_client." + name)
            self.addCleanup(mock.stop)
            setattr(self, name.split(".")[-1], mock.start())

    def test_short_failures_retry_only_the_read_once(self):
        for error in (tls(), socket.gaierror(), ConnectionResetError(), http.client.IncompleteRead(b"partial"),
                      TimeoutError(), ComfyError("gateway", status=502), io.BytesIO(b"")):
            with self.subTest(error=error):
                self._open_worker.reset_mock()
                self._open_worker.side_effect = [error, response(queue())]
                self.assertEqual(COMFY.get_queue(URL), queue())
                first, second = self._open_worker.call_args_list
                self.assertLessEqual(second.args[2], 20)
                for request in (first, second):
                    self.assertEqual(request.args[1].get_method(), "GET")
                    self.assertEqual(request.args[1].full_url, URL + "/queue")

    def test_no_quick_retry_after_expired_budget(self):
        self._open_worker.side_effect = TimeoutError()
        with patch("h3_studio.comfy_client.time.monotonic", side_effect=[0, 20]):
            with self.assertRaisesRegex(WorkerReadError, "超时"):
                COMFY.get_queue(URL)
        self.sleep.assert_not_called()

    def test_auth_certificate_and_invalid_response_do_not_retry_or_leak(self):
        for error, label in [(ssl.SSLCertVerificationError("private"), "证书"),
                             (urllib.error.HTTPError(URL, 403, "private", {}, io.BytesIO(b"private")), "口令"),
                             (ComfyError("private", status=429), "受限"),
                             (io.BytesIO(b"<html>private</html>"), "格式")]:
            with self.subTest(error=error):
                self._open_worker.reset_mock()
                self._open_worker.side_effect = [error]
                with self.assertRaisesRegex(WorkerReadError, label) as caught:
                    COMFY.check_connection(URL)
                self.assertIn("设备检测", str(caught.exception))
                self.assertNotIn("private", str(caught.exception))
                self.assertNotIn(URL, str(caught.exception))
                self.assertFalse(caught.exception.transient)
                self._open_worker.assert_called_once()
        self.sleep.assert_not_called()

    def test_recover_node_inventory_and_report_queue_failure_separately(self):
        attempts = {}

        def open_worker(base, request, timeout, token=None):
            path = request.full_url[len(URL):]
            attempts[path] = attempts.get(path, 0) + 1
            if path == "/system_stats":
                return response({"devices": [{"name": "test"}]})
            if path.startswith("/object_info/"):
                name = path.rsplit("/", 1)[-1]
                if name == "UNETLoader" and attempts[path] == 1:
                    raise tls()
                return response({name: {}})
            if path == "/queue":
                raise tls()
            raise AssertionError(path)

        self._open_worker.side_effect = open_worker
        result = COMFY.check_connection(URL)
        self.assertEqual(result["gpu"], "test")
        self.assertIn("任务队列", result["queue_error"])
        self.assertIn("TLS EOF", result["queue_error"])
        self.assertEqual(attempts["/object_info/UNETLoader"], 2)
        self.assertEqual(attempts["/queue"], 2)
        self.assertNotIn("/object_info", attempts)
        self.assertNotIn("private", str(result))
        self.assertFalse(result["queue"])

    def test_missing_node_404_is_reported_as_missing_not_as_check_failure(self):
        def open_worker(base, request, timeout, token=None):
            path = request.full_url[len(URL):]
            if path == "/system_stats":
                return response({"devices": [{"name": "test"}]})
            name = path.rsplit("/", 1)[-1]
            if path.startswith("/object_info/") and name == "UNETLoader":
                raise urllib.error.HTTPError(URL + path, 404, "missing", {}, io.BytesIO(b""))
            if path.startswith("/object_info/"):
                return response({name: {}})
            return response({"queue_pending": [], "queue_running": []})

        self._open_worker.side_effect = open_worker
        result = COMFY.check_connection(URL)
        self.assertTrue(result["ok"])
        self.assertFalse(result["capabilities"]["core_h3"])
        self.assertTrue(any("/object_info/" in c.args[1].full_url for c in self._open_worker.call_args_list))

    def test_unknown_endpoint_is_redacted_but_never_replayed(self):
        self._open_worker.side_effect = tls()
        with self.assertRaisesRegex(WorkerReadError, "算力查询") as caught:
            COMFY.request_json(URL, "/other")
        self.assertNotIn("private", str(caught.exception))
        self._open_worker.assert_called_once()
        self.sleep.assert_not_called()

    def test_never_replay_post(self):
        for operation in (lambda: COMFY.queue_prompt(URL, {}, "client"), lambda: COMFY.delete_queued(URL, "a"),
                          lambda: COMFY.interrupt(URL, "a"), lambda: COMFY.free_memory(URL)):
            self._open_worker.reset_mock()
            self._open_worker.side_effect = [tls()]
            with self.assertRaises(ComfyError):
                operation()
            self._open_worker.assert_called_once()
            self.assertEqual(self._open_worker.call_args.args[1].get_method(), "POST")
        self.sleep.assert_not_called()

    def test_multiple_jobs_one_poll_backoff_and_recovery(self):
        config.save_json(config.JOBS_PATH, [job("a"), job("b", "running")])
        self._open_worker.side_effect = [tls() for _ in range(12)] + [response(queue(["a"], ["b"]))]
        with patch("h3_studio.jobs.time.time") as clock:
            now = 100
            for count, delay in enumerate([4, 8, 16, 32, 60, 60], 1):
                clock.return_value = now
                records = jobs.refresh_jobs()
                for record in records:
                    self.assertEqual(record["retry_after"], now + delay)
                    self.assertEqual(record["sync_since"], 100)
                    self.assertEqual(record["sync_failures"], count)
                    self.assertEqual(record["status"], "queued" if record["id"] == "a" else "running")
                    self.assertFalse(record["progress"]["live"])
                    self.assertIsNone(record["progress"]["eta"])
                    self.assertEqual("sync_notice" in record, count < 3)
                    self.assertEqual("sync_error" in record, count >= 3)
                meta = history.page("kind=error", None, False)[1]
                self.assertEqual(meta["total"], 0 if count < 3 else 2)
                self.assertEqual(meta["sync_alerts"][URL], "delayed" if count < 3 else "interrupted")
                if count == 1:
                    with self.assertRaises(ValueError):
                        jobs.delete_job("a", forget=True)
                jobs.refresh_jobs()
                self.assertEqual(self._open_worker.call_count, 2 * count)
                now += delay
            clock.return_value = now
            restored = jobs.refresh_jobs()
        self.assertEqual([r["status"] for r in restored], ["running", "queued"])
        self.assertTrue(all(not jobs._SYNC_FIELDS.intersection(r) for r in restored))
        self.assertEqual(history.page("kind=error", None, False)[1]["sync_alerts"], {})
        self.assertEqual(self._open_worker.call_count, 13)

    def test_history_recovery_downloads_once_without_requeue(self):
        config.save_json(config.JOBS_PATH, [job()])
        self._open_worker.side_effect = [response(queue()), tls(), tls(), response(queue()), response({"a": SUCCESS})]
        with patch.object(jobs, "_start_transfer") as transfer:
            item, = jobs.refresh_jobs()
            self.assertIn("任务历史", item["sync_notice"])
            transfer.assert_not_called()
            jobs.wake_reconnected(OTHER)
            self.assertIn("retry_after", jobs._get_job("a"))
            jobs.wake_reconnected(URL)
            self.assertIn("sync_notice", jobs._get_job("a"))
            item, = jobs.refresh_jobs()
            self.assertEqual(item["status"], "downloading")
            transfer.assert_called_once()
            self.assertFalse(jobs._SYNC_FIELDS.intersection(item))
        self.assertTrue(all(call.args[1].get_method() == "GET" for call in self._open_worker.call_args_list))

    def test_lost_receipt_and_permanent_failures_skip_grace_period(self):
        for record, error in [(job(status="unconfirmed", submission_uncertain=True), tls()),
                              (job(cancel_requested=True), tls()), (job(), ComfyError("private", status=401)),
                              (job(), ComfyError("limited", status=429))]:
            config.save_json(config.JOBS_PATH, [record])
            self._open_worker.side_effect = error
            with patch("h3_studio.jobs.time.time", return_value=10):
                current, = jobs.refresh_jobs()
            self.assertIn("sync_error", current)
            self.assertNotIn("sync_notice", current)
            self.assertEqual(current["status"], record["status"])
            if getattr(error, "status", None) == 429:
                self.assertEqual(current["retry_after"], 70)
