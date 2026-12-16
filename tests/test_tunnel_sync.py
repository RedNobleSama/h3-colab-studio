"""Exercise notebook watchdog, actual worker proof and Studio handover without public traffic."""
import asyncio
import hashlib
import io
import json
import os
import sys
from types import SimpleNamespace
from unittest.mock import Mock, patch

from colab import build_notebook, reconnect
from h3_studio import config, jobs, server, tunnel_sync
from tests.studio_test_case import StudioTestCase
from tests.test_job_lifecycle import job, queue

A = "https://original.trycloudflare.com"
B = "https://backup.app.lhr.life"
C = "https://third.lhr.life"
TOKEN = "random-worker-secret-xyz"
SESSION = "1" * 32


def proc():
    return Mock(**{"poll.return_value": None})


class TestPair(StudioTestCase):
    def setUp(self):
        super().setUp()
        config.save_config({"colab_url": A, "colab_token": TOKEN})
        self.sync = tunnel_sync.TunnelSync()
        self.scope = dict(_h3_tunnel_session=SESSION, _H3_DRIVE_ROOT=self.data_dir, ENABLE_TOKEN=True,
                          tunnel_url=A, tunnel_proc=proc(), comfy_proc=proc(), _worker_token=TOKEN)
        self.kernel = {}
        exec(build_notebook.RECONNECT_SRC.replace("/content", str(self.data_dir)), self.kernel)
        self.kernel["start_tunnel_watchdog"] = Mock()
        self.kernel["_local_ready"] = Mock(return_value=True)
        self.kernel["_probe_public_url"] = Mock(return_value=(True, ""))
        self.kernel["_launch_localhost_run"] = Mock(return_value=(proc(), B, None, "", None))
        self.publish()
        app = SimpleNamespace(middlewares=[])
        modules = {
            "server": SimpleNamespace(PromptServer=SimpleNamespace(instance=SimpleNamespace(app=app))),
            "aiohttp": SimpleNamespace(web=SimpleNamespace(middleware=lambda f:f, Response=SimpleNamespace,
                                                            json_response=lambda d, **kw: d)),
        }
        with patch.dict(sys.modules, modules), patch.dict(
            os.environ, H3_AUTH_SHA256=hashlib.sha256(TOKEN.encode()).hexdigest(), H3_TUNNEL_SESSION=SESSION
        ):
            self.worker = {}
            exec(build_notebook.AUTH_SRC.replace("/content", str(self.data_dir)), self.worker)
        self.unreachable = set()
        self.calls = []
        opener = patch("urllib.request.build_opener")
        self.open = opener.start().return_value.open
        self.open.side_effect = self.handle
        self.addCleanup(opener.stop)

    def handle(self, req, **kwargs):
        origin = "https://" + req.host
        self.calls.append((origin, req.selector))
        self.assertEqual(req.get_method(), "GET")
        if origin in self.unreachable:
            raise TimeoutError
        if req.selector == "/queue":
            self.assertEqual(req.get_header("Authorization"), "Bearer " + TOKEN)
            return io.BytesIO(json.dumps(queue(["a"], ["b"])).encode())
        self.assertEqual(req.selector, "/h3/tunnel")
        self.assertIsNone(req.get_header("Authorization"))
        headers = {name.title(): val for name,val in req.header_items()}
        request = SimpleNamespace(headers=headers, path=req.selector, method="GET")
        reply = asyncio.run(self.worker["require_worker_token"](request, None))
        if not isinstance(reply, dict):
            raise ValueError("Denied")
        self.last = json.dumps(reply).encode()
        return io.BytesIO(self.last)

    def publish(self):
        self.kernel["_publish_tunnel_state"](self.scope)

    def maintain(self):
        self.kernel["_maintain_tunnels"](self.scope)

    def tick(self):
        self.sync.tick(server._save_config)

    def pair(self):
        self.maintain()
        self.kernel["_launch_localhost_run"].assert_not_called()
        self.tick()
        self.assertEqual(self.sync.snapshot()["state"], "paired")
        self.maintain()
        self.tick()
        self.assertEqual(self.sync.snapshot()["state"], "ready")

    def test_running_process_unreachable_promote_then_reconnect_jobs_across_restart(self):
        self.pair()
        original = self.scope["tunnel_proc"]
        config.save_json(config.JOBS_PATH, [
            dict(job("a"), colab_url=A, sync_error="offline", retry_after=9999999999),
            dict(job("b"), colab_url=A), dict(job("review", "review"), colab_url=A),
            dict(job("old", "done"), colab_url=A), dict(job("c"), colab_url=C),
            dict(job("uncertain", "unconfirmed"), colab_url=A, submission_uncertain=True),
        ])
        self.unreachable.add(A)
        self.kernel["_probe_public_url"].side_effect = lambda u, **kw: (u != A, "")
        self.sync = tunnel_sync.TunnelSync()
        self.maintain()
        self.tick()
        self.maintain()
        self.assertEqual(config.load_config()["colab_url"], A)
        self.assertEqual(self.scope["tunnel_url"], A)
        self.maintain()
        self.assertEqual(self.scope["tunnel_url"], B)
        original.terminate.assert_called_once()
        self.scope["comfy_proc"].terminate.assert_not_called()
        with patch.object(server.MONITOR, "notify_url_changed") as notify:
            self.tick()
            notify.assert_called_once()
        self.assertEqual(config.load_config()["colab_url"], B)
        self.assertEqual(config.worker_token(B), TOKEN)
        self.assertEqual(jobs._get_job("review")["status"], "review")
        self.assertEqual(jobs._get_job("review")["colab_url"], B)
        self.assertTrue(jobs._get_job("uncertain")["submission_uncertain"])
        self.assertEqual(jobs._get_job("old")["colab_url"], A)
        self.assertEqual(jobs._get_job("c")["colab_url"], C)
        self.assertNotIn("retry_after", jobs._get_job("a"))
        jobs.refresh_jobs("a")
        self.assertEqual(jobs._get_job("a")["status"], "running")
        self.assertNotIn("sync_error", jobs._get_job("a"))
        self.assertEqual(self.sync.snapshot()["previous"], [A])
        for file in ("tunnel-sync.json", "tunnel.json", "h3-tunnel-state.json"):
            self.assertNotIn(TOKEN, (self.data_dir / file).read_text())
        self.assertNotIn(TOKEN, json.dumps(self.sync.snapshot()))
        self.assertTrue(all(path in ("/h3/tunnel", "/queue") for _, path in self.calls))

    def test_unreachable_before_pairing_shows_action_then_recovers(self):
        self.unreachable.add(A)
        self.tick()
        self.assertEqual(self.sync.snapshot()["state"], "retrying")
        self.tick()
        self.assertEqual(self.sync.snapshot()["state"], "unpaired")
        self.unreachable.clear()
        self.pair()

    def test_local_network_failure_only_and_no_flapping(self):
        self.pair()
        self.unreachable.add(A)
        self.tick()
        self.tick()
        self.assertEqual(config.load_config()["colab_url"], B)
        self.unreachable.clear()
        self.tick()
        self.assertEqual(config.load_config()["colab_url"], B)
        self.unreachable.add(B)
        self.tick()
        self.tick()
        self.assertEqual(config.load_config()["colab_url"], A)
        self.assertEqual(self.sync.snapshot()["previous"], [B])

    def test_circular_signed_hints_probe_once_and_prefer_new_primary(self):
        self.pair()
        self.unreachable.add(A)
        self.tick()
        self.calls.clear()

        def rotating(req, **kwargs):
            origin = "https://" + req.host
            if req.selector == "/h3/tunnel" and origin in (B, C):
                self.scope.update(tunnel_url=C if origin == B else B, _h3_backup_url=origin)
                self.publish()
            return self.handle(req, **kwargs)

        self.open.side_effect = rotating
        self.tick()
        self.assertEqual(self.calls, [(A, "/h3/tunnel"), (B, "/h3/tunnel"), (C, "/h3/tunnel"), (C, "/queue")])
        self.assertEqual(config.load_config()["colab_url"], C)
        self.assertFalse(config.worker_token(B))

    def test_new_primary_needs_same_session_and_readable_queue_before_switching(self):
        self.pair()
        self.unreachable.add(A)
        self.scope.update(tunnel_url=C)
        self.publish()
        self.tick()
        self.calls.clear()
        with patch.object(tunnel_sync.COMFY, "request_json", return_value={}) as unreadable:
            self.tick()
        self.assertEqual([call.args[0] for call in unreadable.call_args_list], [C, B])
        self.assertEqual(config.load_config()["colab_url"], A)
        self.assertFalse(config.worker_token(C))
        self.calls.clear()

        def different_session(req, **kwargs):
            if "https://" + req.host == C:
                self.scope["_h3_tunnel_session"] = self.worker["_session"] = "2" * 32
                self.publish()
            return self.handle(req, **kwargs)

        self.open.side_effect = different_session
        self.tick()
        self.assertEqual(self.calls, [(A, "/h3/tunnel"), (B, "/h3/tunnel"), (C, "/h3/tunnel"), (B, "/queue")])
        self.assertEqual(config.load_config()["colab_url"], B)
        self.assertFalse(config.worker_token(C))

    def test_spare_expiry_fixed_and_auth_protection(self):
        self.pair()
        backup = self.scope["_h3_backup_proc"]
        self.scope.update(USE_NAMED_TUNNEL=True, NAMED_TUNNEL_URL=A)
        self.maintain()
        backup.terminate.assert_called_once()
        self.assertNotIn("_h3_backup_url", self.scope)
        self.scope["tunnel_proc"].poll.return_value = 1
        self.kernel["_local_ready"].return_value = False
        with self.assertRaises(RuntimeError):
            self.maintain()
        self.scope["comfy_proc"].terminate.assert_not_called()

    def test_replay_forged_target_wrong_token_or_new_session_never_get_bearer(self):
        self.pair()
        with self.assertRaises(ValueError):
            tunnel_sync._discover(A, TOKEN + "!")
        replay = self.last
        self.open.side_effect = lambda *a, **kw: io.BytesIO(replay)
        with self.assertRaises(ValueError):
            tunnel_sync._discover(A, TOKEN)
        self.open.side_effect = self.handle
        self.scope["_h3_backup_url"] = B + ".invalid"
        self.publish()
        with self.assertRaises(ValueError):
            tunnel_sync._discover(A, TOKEN)
        self.scope.update(_h3_backup_url=B, _h3_tunnel_session="2"*32)
        self.worker["_session"] = "2"*32
        self.publish()
        self.tick()
        self.assertEqual(self.sync.snapshot()["state"], "different")
        self.unreachable.add(A)
        self.tick()
        self.tick()
        self.assertFalse(config.worker_token(B))
        self.assertTrue(all(path == "/h3/tunnel" for _,path in self.calls))

    def test_manual_change_or_disabled_during_probe_wins(self):
        self.pair()
        self.unreachable.add(A)
        self.tick()
        with patch.object(tunnel_sync.COMFY, "request_json", side_effect=lambda *a,**kw:
                          (config.save_config({"colab_url": C}), queue())[1]):
            self.tick()
        self.assertEqual(config.load_config()["colab_url"], C)
        self.assertFalse(config.worker_token(B))
        config.save_config({"colab_url": A, "auto_tunnel_sync": False})
        self.open.reset_mock()
        self.tick()
        self.open.assert_not_called()
        self.assertEqual(self.sync.snapshot()["state"], "off")

    def test_drive_hint_requires_live_proof_and_readable_queue(self):
        self.tick()
        self.unreachable.add(A)
        self.scope.update(tunnel_url=C)
        self.publish()
        self.tick()
        with patch.dict(os.environ, H3_TUNNEL_FILE=str(self.data_dir / "tunnel.json")):
            with patch.object(tunnel_sync.COMFY, "request_json", return_value={}):
                self.tick()
            self.assertFalse(config.worker_token(C))
            self.tick()
        self.assertEqual(config.load_config()["colab_url"], C)

    def test_fixed_domain_reports_fixed_state_without_switching(self):
        config.save_config({"colab_url": "https://h3.example.com", "colab_token": TOKEN})
        self.tick()
        self.assertEqual(self.sync.snapshot()["state"], "fixed")
        self.assertEqual(self.sync.snapshot()["url"], "https://h3.example.com")
        self.assertEqual(self.calls, [])
