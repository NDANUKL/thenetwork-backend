import importlib.util
import sys
import types
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class ArchivedFeedbackTests(unittest.TestCase):
    def test_feedback_controller_blocks_creation_updates_and_deletion(self):
        spec = importlib.util.spec_from_file_location("feedback_controller", Path(__file__).resolve().parents[1] / "fieldpulse/fieldpulse/doctype/dd_beta_feedback/dd_beta_feedback.py")
        controller = importlib.util.module_from_spec(spec)
        self.frappe = MagicMock()
        self.frappe.throw.side_effect = PermissionError
        with patch.dict(sys.modules, {"frappe":self.frappe,"frappe.model":types.ModuleType("frappe.model"),"frappe.model.document":types.SimpleNamespace(Document=object)}):
            spec.loader.exec_module(controller)
        document = controller.DDBetaFeedback()
        document.flags = {}
        document.is_new = lambda: True
        with self.assertRaises(PermissionError): document.validate()
        document.flags = {"beta_feedback_submission":True}
        with self.assertRaises(PermissionError): document.validate()
        document.is_new = lambda: False
        with self.assertRaises(PermissionError): document.validate()
        with self.assertRaises(PermissionError): document.on_trash()
