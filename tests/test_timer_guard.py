"""Tests for the timer-save overwrite guard."""

from __future__ import annotations

from tabkeep.cli import timer_save_skip_reason

BOOT = 1_000_000.0


class TestTimerSaveSkipReason:
    def test_empty_snapshot_skipped(self):
        assert timer_save_skip_reason(
            new_has_windows=False, prev_saved_ts=BOOT + 60,
            boot_ts=BOOT, restored_since_boot=False) is not None

    def test_preboot_state_not_restored_skipped(self):
        # The reboot-clobber bug: state predates boot, user hasn't restored
        assert timer_save_skip_reason(
            new_has_windows=True, prev_saved_ts=BOOT - 3600,
            boot_ts=BOOT, restored_since_boot=False) is not None

    def test_preboot_state_after_restore_saves(self):
        assert timer_save_skip_reason(
            new_has_windows=True, prev_saved_ts=BOOT - 3600,
            boot_ts=BOOT, restored_since_boot=True) is None

    def test_same_boot_state_saves(self):
        assert timer_save_skip_reason(
            new_has_windows=True, prev_saved_ts=BOOT + 120,
            boot_ts=BOOT, restored_since_boot=False) is None

    def test_manual_save_resumes_timer(self):
        # After a manual save, prev_saved_ts >= boot, so timer proceeds
        assert timer_save_skip_reason(
            new_has_windows=True, prev_saved_ts=BOOT + 5,
            boot_ts=BOOT, restored_since_boot=False) is None
