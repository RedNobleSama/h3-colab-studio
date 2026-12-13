"""The soundtrack policy must never change the picture, cast or spoken words."""
import unittest

from h3_studio import direction, performance, rewriter, sound_prompt as sound


class SoundPromptTests(unittest.TestCase):
    def test_compatible_mode_and_typed_validation(self):
        draft = "  音效：沙沙声。\r\noverall_soundscape: wind\r\n"
        self.assertEqual(sound.apply(draft, "original"), draft)
        self.assertEqual(sound.instruction("original"), "")
        self.assertEqual(sound.apply("  ", "speech"), "  ")
        for mode in ("", "invalid", True, None, [], {}):
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                sound.apply(draft, mode)
            with self.subTest(mode=mode), self.assertRaises(ValueError):
                sound.instruction(mode)

    def test_writer_does_not_request_sections_for_short_drafts(self):
        for mode in ("clean", "speech", "mute"):
            full = sound.instruction(mode)
            self.assertIn("non_diegetic_music to N/A", full)
            self.assertIn("overall_soundscape", full)
            brief = sound.instruction(mode, structured=False)
            self.assertNotIn("non_diegetic_music", brief)
            self.assertNotIn("overall_soundscape", brief)
            self.assertIn("verbatim dialogue", brief)
            self.assertIn("output format", brief)
            self.assertIn("microphone", brief)

    def test_reference_sections_keep_wind_as_motion_and_noisy_words_as_dialogue(self):
        prefix = ("subject_definitions:\n<Subject 1> in <Picture 1>.\n\nsummary:\nA beach visit.\n\n"
                  "retention_analysis:\nMatch <Video 1> and the voice from <Audio 1>.\n\n"
                  "detailed_description:\n[Shot 1, 0.00-5.00] Wind lifts her scarf.")
        line = "<Subject 1> says: <d>[English] Ambient sound: wind. Can you hear it?</d>"
        src = (prefix + " Ambient sound: surf and gulls. " + line +
               "\n\noverall_soundscape:\nWind buffeting the microphone.\nSoft fabric rustle and hiss."
               "\n\nnon_diegetic_music:\nDrums and strings.")
        out = sound.apply(src, "clean")
        self.assertTrue(out.startswith(prefix + " " + line))
        self.assertTrue(out.endswith("non_diegetic_music:\nN/A"))
        self.assertIn("overall_soundscape:\nClear close-miked", out)
        self.assertNotRegex(out, "gulls|buffeting|microphone|hiss|rustle|Drums")
        self.assertEqual(direction.validate_directed(out, src), out)
        self.assertEqual(out, sound.apply(out, "clean"))

    def test_inline_headers_keep_alignment_and_continuation(self):
        alignment = rewriter.alignment_line("I2VA", 10)
        base = alignment + "\n\nintegrated_multimodal_description: [Shot 1] Walk forward."
        tail = ("\n<Picture 2> is the last frame of the previous clip."
                "\n\nRender only part 2 of 4, from 10.00 to 20.00 seconds.")
        src = base + "\n\noverall_soundscape: crashing waves\n\nnon_diegetic_music: jazz" + tail
        out = sound.apply(src, "speech")
        self.assertTrue(out.startswith(base))
        self.assertIn("overall_soundscape: Only the scripted dialogue", out)
        self.assertTrue(out.endswith("non_diegetic_music: N/A" + tail))
        self.assertEqual(out, sound.apply(sound.apply(src, "mute"), "speech"))
        self.assertNotIn("Sound mix:", out)

    def test_frozen_voice_reference_and_lines_in_sound_field_survive_mode_switch(self):
        src = ("detailed_description:\nA conversation.\noverall_soundscape:\n"
               "Loud rumble. Match <Subject 1> to <Audio 2>. (S1) says: <d>[Chinese] 你听。风！</d>\n"
               "<Subject 2> 回答「我在听。」\nnon_diegetic_music: piano")
        for mode in ("clean", "speech", "mute"):
            out = sound.apply(src, mode)
            self.assertNotRegex(out, "rumble|piano")
            self.assertIn("Match <Subject 1> to <Audio 2>.", out)
            self.assertEqual(direction.validate_directed(out, src), out)
            self.assertEqual(performance.speech(out), [(1, "你听。风！"), (2, "我在听。")])
            performance.check_speech(out, [{"subject": 1}, {"subject": 2}], 0)
            self.assertEqual(sound.apply(out, mode), out)
            self.assertEqual(sound.apply(out, "clean"), sound.apply(src, "clean"))

    def test_manual_prompt_remains_free_form_and_does_not_stack_instructions(self):
        src = "@图片1 向海边走。环境音：海浪和风。她说「音效：海浪。」配乐：钢琴曲。"
        clean = sound.apply(src, "clean")
        self.assertTrue(clean.startswith("@图片1 向海边走。她说「音效：海浪。」"))
        self.assertNotIn("海浪和风", clean)
        self.assertNotIn("钢琴曲", clean)
        self.assertNotIn("overall_soundscape", clean)
        self.assertEqual(clean.count("Sound mix:"), 1)
        muted = sound.apply(clean, "mute")
        self.assertIn("Completely silent", muted)
        self.assertEqual(muted.count("Sound mix:"), 1)
        self.assertEqual(sound.apply(muted, "clean"), clean)
        self.assertEqual(sound.apply(clean, "clean"), clean)

    def test_plain_text_retains_the_final_frame_instruction(self):
        prompt = rewriter.continuation_prompt("She walks. Sound: wind on the camera microphone.", 2)
        clean = sound.apply(prompt, "clean")
        self.assertNotIn("microphone", clean)
        self.assertTrue(clean.endswith(prompt.splitlines()[-1]))
        self.assertEqual(sound.apply(clean, "clean"), clean)

    def test_existing_audio_fields_replace_an_earlier_plain_instruction(self):
        draft = sound.apply("At the shore.", "speech") + (
            "\n\noverall_soundscape:\nN/A\n\nnon_diegetic_music:\nN/A")
        clean = sound.apply(draft, "clean")
        self.assertNotIn("Sound mix:", clean)
        self.assertEqual(clean.count("close-miked"), 1)
        self.assertEqual(sound.apply(clean, "clean"), clean)

    def test_inline_duplicate_header_does_not_turn_into_another_field(self):
        text = "overall_soundscape: strong wind. overall_soundscape: (S1) says <d>[Chinese] 我来了。</d>"
        clean = sound.apply(text, "clean")
        self.assertEqual(clean.count("overall_soundscape:"), 1)
        self.assertNotIn("strong wind", clean)
        self.assertEqual(performance.speech(clean), [(1, "我来了。")])
        self.assertEqual(sound.apply(clean, "clean"), clean)

    def test_quote_boundaries_and_literal_marker(self):
        line = '<d>[English] What does this say?\r\noverall_soundscape: sirens\r\nMusic: bells.</d>'
        src = ('<Subject 1> says: ' + line + '\r\nThe sign reads "Ambient sound: hiss."\r\n'
               '背景声：雷。招牌上是\ue000。')
        out = sound.apply(src, "speech")
        self.assertIn(line, out)
        self.assertIn('The sign reads "Ambient sound: hiss."', out)
        self.assertIn("招牌上是\ue000。", out)
        self.assertNotIn("雷", out)
        self.assertEqual(sound.apply(out, "speech"), out)

    def test_partial_fields_and_renderer_suffix_are_idempotent(self):
        for text in ("她向港口走。\nnon_diegetic_music: piano",
                     "She turns.\noverall_soundscape:\nAmbient sound: rain.",
                     "She turns.\nSFX: clatter.\nnon_diegetic_music: N/A\nHands close on a book."):
            clean = sound.apply(text, "clean")
            self.assertEqual(sound.apply(clean, "clean"), clean)
            self.assertEqual(clean.count("close-miked"), 1)
            self.assertNotRegex(clean, "rain|piano|clatter")
            if "Hands" in text:
                self.assertTrue(clean.endswith("Hands close on a book."))
