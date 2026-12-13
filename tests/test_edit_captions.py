"""Caption edits need only the supplied clips and their exported SRT text."""
from __future__ import annotations

import unittest

from h3_studio import edit_captions, postprocess as post


def _clip(srt="", start=0, end=48, **changes):
    return {"srt": srt, "start": start, "end": end, "frames": 48, "duration": 2.0, **changes}


class TestEditCaptions(unittest.TestCase):
    def test_trim_both_edges_keep_silent_clips_and_repeat_selection(self):
        source = "\n".join([post._cue(8, 0, 300, "前文"),
                            post._cue(9, 400, 750, "早安\nGood morning"),
                            post._cue(10, 800, 1700, "后文"),
                            post._cue(11, 1800, 2000, "片尾")])
        selection = _clip("\ufeff" + source.replace("\n", "\r\n"), start=12, end=36)
        result = edit_captions.splice([selection, _clip(" \t", end=12), selection])
        expected = "\n".join([post._cue(1, 0, 250, "早安\nGood morning"),
                              post._cue(2, 300, 1000, "后文"),
                              post._cue(3, 1500, 1750, "早安\nGood morning"),
                              post._cue(4, 1800, 2500, "后文")])
        self.assertEqual(result, expected)
        self.assertEqual(post.normalize_srt(result, 2.5), result)

    def test_empty_and_touching_cues_leave_no_track(self):
        source = post._cue(1, 0, 500, "左") + "\n" + post._cue(2, 1500, 1900, "右")
        silent = _clip()
        del silent["srt"]
        self.assertEqual(edit_captions.splice([_clip(source, 12, 36), silent, _clip()]), "")
        self.assertEqual(edit_captions.splice([]), "")

    def test_single_frame_repeats_round_absolute_positions(self):
        piece = _clip(post._cue(1, 42, 83, "短"), 1, 2)
        result = edit_captions.splice([piece] * 16)
        expected = "\n".join(post._cue(i + 1, round(i * 1000 / 24), round((i + 1) * 1000 / 24), "短")
                             for i in range(16))
        self.assertEqual(result, expected)
        self.assertEqual(post.normalize_srt(result, 16 / 24), result)

    def test_tolerate_one_frame_of_source_rounding_but_never_exceed_edit(self):
        clip = _clip(post._cue(2, 900, 1066, "末句"), end=25, frames=25, duration=1.062)
        self.assertEqual(edit_captions.splice([clip]), post._cue(1, 900, 1042, "末句"))
        shorter = _clip(post._cue(1, 900, 1000, "末句"), end=24, frames=24, duration=0.99)
        self.assertEqual(edit_captions.splice([shorter]), post._cue(1, 900, 990, "末句"))

    def test_invalid_source_and_selection_report_segment_and_recovery(self):
        overlap = post._cue(1, 0, 1000, "A") + "\n" + post._cue(2, 999, 1500, "B")
        invalid = [_clip(text) for text in (None, "坏字幕", overlap, "x" * 100_001, "\x00",
                                             post._cue(1, 0, 100, "\ud800"), post._cue(1, 0, 2043, "越界"))]
        invalid += [{}, _clip(start=-1), _clip(start=48), _clip(start=True), _clip(end=49),
                    _clip(end=3.5), _clip(frames=49), _clip(duration=float("nan"))]
        for i, clip in enumerate(invalid):
            with self.subTest(i=i), self.assertRaisesRegex(ValueError, "第 2 段.*关闭.*保留字幕"):
                edit_captions.splice([_clip(), clip])

    def test_character_limit_includes_cue_headers_and_separators(self):
        n = 50_000 - len(post._cue(1, 0, 100, ""))
        full = _clip(post._cue(1, 0, 100, "台" * n))
        shorter = _clip(post._cue(1, 0, 100, "词" * (n - 1)))
        self.assertEqual(len(edit_captions.splice([full, shorter])), 100_000)
        with self.assertRaisesRegex(ValueError, "第 2 段.*10 万.*关闭.*保留字幕"):
            edit_captions.splice([full, full])
