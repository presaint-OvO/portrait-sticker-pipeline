import unittest
from unittest.mock import patch
from reviewer import patches, judge

class LocalEdits(unittest.TestCase):
    def setUp(self):
        self.prompt=("Round irises touching curved lower lids. Short wavy mouth. "
                     "Float one black doodle in the upper left. "
                     "Draw three loose loops. Give the doodle a clean white edge.")
        self.v=dict(issues=["emotion"],checks={k:{"ok":k!="face"} for k in judge.VISUAL_KEYS})
        self.edit=dict(part="eyes",old="touching",new="extending fully to")

    def test_changes_only_the_named_region_and_keeps_previous_edits(self):
        x=patches.apply(self.prompt,[self.edit],self.v)
        y=patches.apply(x,[dict(part="mouth",old="wavy",new="thin wavy")],self.v)
        self.assertEqual(y,self.prompt.replace("touching","extending fully to").replace("wavy","thin wavy"))

    def test_scope_ambiguity_and_budget(self):
        for e in (dict(part="symbol",old="one black doodle",new="two doodles"),
                  dict(part="eyes",old="three loose loops",new="one"),
                  dict(part="eyes",old="touching",new="touching with two stars"),
                  dict(part="eyes",old="touching",new="red mouth"),
                  dict(part="eyes",old="irises",new=" ".join(["eyes"]*15)),
                  dict(part="eyes",old="missing",new="dark"),
                  dict(part="eyes",old="doodle",new="different"),
                  dict(part="eyes",old="",new="REPLACE: all of it")):
            with self.subTest(edit=e),self.assertRaises(ValueError):
                patches.apply(self.prompt,[e],self.v)
        with self.assertRaises(ValueError):
            patches.apply(self.prompt,[self.edit]*2,self.v)

    def test_edge_alone_is_not_a_symbol_redesign(self):
        self.v["checks"]["face"]["ok"]=True
        self.v["checks"]["edges"]["ok"]=False
        self.v["issues"]=["finish"]
        x=patches.apply(self.prompt,[dict(part="edge",old="clean white edge",new="continuous opaque white rim")],self.v)
        self.assertIn("one black doodle in the upper left. Draw three loose loops",x)
        with self.assertRaises(ValueError):
            patches.apply(self.prompt,[dict(part="edge",old="clean white edge",new="two new doodles with borders")],self.v)

    def test_repair_only_retry_cannot_revote(self):
        row=dict(target=self.prompt,kind="upset")
        v=dict(self.v,evidence="虹膜未触及下眼缘",verdict="fail")
        with patch.object(judge,"invoke",return_value={"fix":[self.edit]}) as call:
            result=judge.microfix(row,v,[dict(part="symbol",old="",new="Two stars")],None)
            self.assertEqual(result,[self.edit])
            self.assertEqual(call.call_args.args[0],[])
            self.assertEqual(v["verdict"],"fail")

    def test_white_rim_hint_only_offers_unique_edge_text(self):
        target=("Keep the white background. Give each a clearly visible opaque white sticker rim "
                "surrounding its gold outline. Keep the white edge. Keep the white edge.")
        self.assertEqual(judge.correction_hint(target,["eyes"]),"")
        hint=judge.correction_hint(target,["edge"])
        self.assertIn("opaque white sticker rim",hint)
        self.assertNotIn("white edge",hint)
        self.assertNotIn("white background",hint)
        self.assertNotIn("gold outline",hint)
