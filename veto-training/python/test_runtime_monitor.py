"""Injected runtime evidence; no torch, GPU or training required."""
import unittest
import subprocess
import threading
from unittest.mock import call, patch

from runtime_monitor import RuntimeMonitor


class RuntimeMonitorTest(unittest.TestCase):
    def setUp(self):
        self.records = []
        self.monitor = RuntimeMonitor("injected-run", self.records.append, 10, 20)

    def test_exception_chain_and_unknown_code(self):
        try:
            try:
                raise ValueError("injected cause")
            except ValueError as cause:
                raise RuntimeError("CUDA error: injected failure") from cause
        except RuntimeError as error:
            self.monitor.exception(error)
        record = self.records[-1]
        self.assertIn("injected cause", record["traceback"])
        self.assertIn("CUDA error: injected failure", record["traceback"])
        self.assertIsNone(record["cuda_error_code"])
        self.assertFalse(record["failed_state_recoverable"])

    def test_progress_and_stall_are_distinct_and_deduplicated(self):
        self.monitor.check_progress()
        self.assertEqual([], self.records)
        self.monitor.last_progress -= 11
        self.monitor.check_progress()
        self.assertEqual("slow_step", self.records[-1]["kind"])
        self.monitor.last_progress -= 11
        self.monitor.check_progress()
        self.monitor.check_progress()
        self.assertEqual(2, len(self.records))
        self.assertEqual("no_progress", self.records[-1]["kind"])
        self.monitor.progress(phase="optimizer_complete")
        self.assertEqual("progress_resumed", self.records[-1]["kind"])

    def test_permission_failure_is_unavailable(self):
        with patch("runtime_monitor.os.name", "nt"), patch.object(
                self.monitor, "query_windows", side_effect=PermissionError("injected denied")) as query:
            self.monitor.watch_windows()
        self.assertEqual(1, query.call_count)
        self.assertEqual("monitor_unavailable", self.records[-1]["kind"])
        self.assertIn("denied", self.records[-1]["message"])

    def test_timeout_recovery_keeps_raw_failure_and_the_same_cursor(self):
        batch = dict(cursor=101, oldest=1, events=[])
        with patch.object(self.monitor, "query_windows", side_effect=[
                subprocess.TimeoutExpired("injected event read", 20), batch]) as query, \
                patch.object(self.monitor.stopped, "wait", return_value=False):
            self.assertIs(batch, self.monitor.read_windows(100))
        self.assertEqual([call(100), call(100)], query.call_args_list)
        failure, recovery = self.records
        self.assertEqual("monitor_incomplete", failure["kind"])
        self.assertEqual(100, failure["last_successful_cursor"])
        self.assertEqual(3, failure["query_attempt_limit"])
        self.assertIn("TimeoutExpired", failure["traceback"])
        self.assertEqual("windows_monitor_recovered", recovery["kind"])
        self.assertEqual(101, recovery["recovered_cursor"])
        self.assertTrue(recovery["incomplete"])
        self.assertTrue(self.monitor.incomplete)

    def test_catchup_after_timeout_reports_each_new_driver_record_once(self):
        event = dict(event_id=153, record_id=101, provider="nvlddmkm",
                     event_time="2026-11-15T00:00:00Z", message="injected event", xml="<Event/>")
        batch = dict(cursor=101, oldest=1, events=[event])
        with patch("runtime_monitor.os.name", "nt"), patch.object(
                self.monitor, "query_windows", side_effect=[
                    dict(cursor=100, oldest=1, events=[]),
                    subprocess.TimeoutExpired("injected event read", 20), batch, batch]) as query, \
                patch.object(self.monitor.stopped, "wait", side_effect=[False, False, False, True]):
            self.monitor.watch_windows()
        self.assertEqual([call(None), call(100), call(100), call(101)], query.call_args_list)
        events = [record for record in self.records if record["kind"] == "windows_driver_event"]
        self.assertEqual(1, len(events))
        self.assertEqual(101, events[0]["record_id"])
        self.assertNotIn("cuda_error_code", events[0])

    def test_three_timed_out_reads_stop_visibly_without_an_unbounded_retry(self):
        with patch("runtime_monitor.os.name", "nt"), patch.object(
                self.monitor, "query_windows", side_effect=[
                    dict(cursor=100, oldest=1, events=[]),
                    *[subprocess.TimeoutExpired("injected event read", 20) for _ in range(3)]]) as query, \
                patch.object(self.monitor.stopped, "wait", return_value=False):
            self.monitor.watch_windows()
        self.assertEqual(4, query.call_count)
        self.assertEqual(3, sum(record["kind"] == "monitor_incomplete" for record in self.records))
        self.assertEqual("monitor_unavailable", self.records[-1]["kind"])
        self.assertTrue(self.monitor.incomplete)

    def test_cursor_gap_is_incomplete(self):
        with patch("runtime_monitor.os.name", "nt"), patch.object(
                self.monitor, "query_windows", side_effect=[
                    dict(cursor=100, oldest=1, events=[]),
                    dict(cursor=3000, oldest=953, events=[])]), patch.object(
                        self.monitor.stopped, "wait", side_effect=[False, True]):
            self.monitor.watch_windows()
        self.assertEqual("monitor_incomplete", self.records[-1]["kind"])
        self.assertTrue(self.monitor.incomplete)

    def test_shutdown_drains_a_slow_in_flight_batch_before_ending(self):
        entered = threading.Event()
        event = dict(event_id=153, record_id=101, provider="nvlddmkm",
                     message="injected final event", xml="<Event/>")

        def query(cursor=None):
            if cursor is None:
                return dict(cursor=100, oldest=1, events=[])
            entered.set()
            self.assertTrue(self.monitor.stopped.wait(5))
            threading.Event().wait(1.1)
            return dict(cursor=101, oldest=1, events=[event])

        with patch("runtime_monitor.os.name", "nt"), patch.object(
                self.monitor, "query_windows", side_effect=query) as reader:
            self.monitor.start()
            try:
                self.assertTrue(entered.wait(5))
            finally:
                self.monitor.close()
        self.assertEqual([call(None), call(100)], reader.call_args_list)
        self.assertEqual(["windows_monitor_started", "windows_driver_event", "monitor_ended"],
                         [record["kind"] for record in self.records])
        self.assertFalse(self.records[-1]["incomplete"])

    def test_shutdown_keeps_an_actual_timeout_without_retrying(self):
        entered = threading.Event()

        def query(cursor=None):
            if cursor is None:
                return dict(cursor=100, oldest=1, events=[])
            entered.set()
            self.assertTrue(self.monitor.stopped.wait(5))
            raise subprocess.TimeoutExpired("injected event read", 20)

        with patch("runtime_monitor.os.name", "nt"), patch.object(
                self.monitor, "query_windows", side_effect=query) as reader:
            self.monitor.start()
            try:
                self.assertTrue(entered.wait(5))
            finally:
                self.monitor.close()
        self.assertEqual([call(None), call(100)], reader.call_args_list)
        self.assertEqual(["windows_monitor_started", "monitor_incomplete", "monitor_ended"],
                         [record["kind"] for record in self.records])
        self.assertEqual("TimeoutExpired", self.records[-2]["exception_type"])
        self.assertTrue(self.records[-1]["incomplete"])

    def test_stuck_reader_remains_visible_after_shutdown_deadline(self):
        release = threading.Event()
        self.monitor.progress_thread = threading.Thread(target=lambda: None)
        self.monitor.windows_thread = threading.Thread(target=release.wait, daemon=True)
        self.monitor.progress_thread.start()
        self.monitor.windows_thread.start()
        try:
            with patch("runtime_monitor.WINDOWS_QUERY_TIMEOUT", 0.01), patch(
                    "runtime_monitor.WINDOWS_SHUTDOWN_GRACE", 0):
                self.monitor.close()
        finally:
            release.set()
            self.monitor.windows_thread.join(timeout=1)
        self.assertEqual(["monitor_incomplete", "monitor_ended"],
                         [record["kind"] for record in self.records])
        self.assertEqual("windows", self.records[0]["worker"])
        self.assertTrue(self.records[-1]["incomplete"])

    def test_existing_record_is_not_alerted_again(self):
        with patch("runtime_monitor.os.name", "nt"), patch.object(
                self.monitor, "query_windows", side_effect=[
                    dict(cursor=100, oldest=1, events=[]),
                    dict(cursor=100, oldest=1, events=[dict(record_id=100)])]), patch.object(
                        self.monitor.stopped, "wait", side_effect=[False, True]):
            self.monitor.watch_windows()
        self.assertEqual(["windows_monitor_started"], [record["kind"] for record in self.records])

    def test_event_153_preserves_evidence_without_cuda_interpretation(self):
        event = dict(event_id=153, record_id=101, provider="nvlddmkm",
                     event_time="2026-11-12T01:00:00Z", message="injected driver event",
                     xml="<Event>injected</Event>")
        with patch("runtime_monitor.os.name", "nt"), patch.object(
                self.monitor, "query_windows", side_effect=[
                    dict(cursor=100, oldest=1, events=[]),
                    dict(cursor=101, oldest=1, events=[event])]), patch.object(
                        self.monitor.stopped, "wait", side_effect=[False, True]):
            self.monitor.watch_windows()
        record = self.records[-1]
        self.assertEqual("windows_driver_event", record["kind"])
        self.assertEqual(event["xml"], record["xml"])
        self.assertNotIn("cuda_error_code", record)
        self.assertIn("unknown", record["attribution"])

    def test_unavailable_windows_message_preserves_original_xml_and_payload(self):
        xml = ('<Event xmlns="http://schemas.microsoft.com/win/2004/08/events/event">'
               '<EventData><Data>injected driver data</Data><Binary>0099</Binary></EventData></Event>')
        self.monitor.report_windows_event("windows_driver_event", dict(
            event_id=153, record_id=101, provider="nvlddmkm", message=None, xml=xml))
        record = self.records[-1]
        self.assertEqual("unavailable", record["message_status"])
        self.assertIsNone(record["message"])
        self.assertEqual(xml, record["xml"])
        self.assertIn("injected driver data", record["raw_event_data"])
        self.assertIn("0099", record["raw_event_data"])
        self.assertNotIn("cuda_error_code", record)

    def test_unreadable_payload_does_not_hide_the_driver_event(self):
        self.monitor.report_windows_event("windows_driver_event", dict(
            event_id=153, message=None, xml="injected invalid XML"))
        self.assertEqual("windows_driver_event", self.records[-1]["kind"])
        self.assertEqual("unavailable", self.records[-1]["event_data_status"])


if __name__ == "__main__":
    unittest.main()
