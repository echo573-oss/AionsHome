package com.aion.chat;

import org.junit.Test;

import java.util.HashMap;
import java.util.Map;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class StepCounterTrackerTest {
    private static final class MemoryStore implements StepCounterTracker.Store {
        final Map<String, Float> floats = new HashMap<>();
        final Map<String, String> strings = new HashMap<>();
        int baselineCommits = 0;

        @Override
        public float getFloat(String key, float defaultValue) {
            Float v = floats.get(key);
            return v != null ? v : defaultValue;
        }

        @Override
        public String getString(String key, String defaultValue) {
            String v = strings.get(key);
            return v != null ? v : defaultValue;
        }

        @Override
        public void commitBaseline(float dayStart, float rebootOffset, float lastKnown, String resetDate) {
            baselineCommits++;
            floats.put(AionPushService.PREF_STEP_DAY_START, dayStart);
            floats.put(AionPushService.PREF_STEP_REBOOT_OFFSET, rebootOffset);
            floats.put(AionPushService.PREF_STEP_LAST_KNOWN, lastKnown);
            strings.put(AionPushService.PREF_STEP_RESET_DATE, resetDate);
        }

        @Override
        public void updateLastKnown(float lastKnown) {
            floats.put(AionPushService.PREF_STEP_LAST_KNOWN, lastKnown);
        }
    }

    @Test
    public void getTodayStepsDoesNotWriteZeroBaselineWhileRestorePending() {
        MemoryStore store = new MemoryStore();
        StepCounterTracker tracker = new StepCounterTracker(store);

        assertTrue(tracker.beginRestoreIfNeeded("2026-11-23", 1_000L));
        tracker.onSensorReading(5000f, "2026-11-23", 1_100L);

        // 定位线程在服务端恢复尚未完成时调用 getTodaySteps()：必须返回缺失(-1)且绝不写基线
        assertEquals(-1, tracker.getTodaySteps("2026-11-23", 1_200L));
        assertEquals(0, store.baselineCommits);
        assertEquals(-1f, store.getFloat(AionPushService.PREF_STEP_DAY_START, -1f), 0.01f);

        // 服务端恢复返回当日已走 3200 步 → 一次性原子提交基线与恢复偏移
        tracker.completeServerRestore(3200, "2026-11-23", "2026-11-23", 1_500L);
        assertFalse(tracker.isRestorePending());
        assertEquals(1, store.baselineCommits);

        tracker.onSensorReading(5025f, "2026-11-23", 2_000L);
        assertEquals(3225, tracker.getTodaySteps("2026-11-23", 2_100L));
    }

    @Test
    public void slowHttpPastTwentySecondsStaysPendingAndRestoresWithoutZeroOverwrite() {
        MemoryStore store = new MemoryStore();
        StepCounterTracker tracker = new StepCounterTracker(store);

        assertTrue(tracker.beginRestoreIfNeeded("2026-11-23", 1_000L));
        tracker.onSensorReading(7000f, "2026-11-23", 1_100L);

        // 第 21 秒 HTTP 仍在途（< 30s HTTP / 35s 守卫）：既不得写入 0 基线，也不得上报假 0
        assertEquals(-1, tracker.getTodaySteps("2026-11-23", 21_001L));
        assertEquals(-1, tracker.getReportableTodaySteps("2026-11-23", 21_001L));
        assertEquals(0, store.baselineCommits);

        // 第 22 秒服务端成功返回 3200 步：正常写入并可上报 3200
        tracker.completeServerRestore(3200, "2026-11-23", "2026-11-23", 22_000L);
        assertFalse(tracker.isRestorePending());
        assertFalse(tracker.isRestoreUnconfirmed());
        assertEquals(3200, tracker.getTodaySteps("2026-11-23", 22_100L));
        assertEquals(3200, tracker.getReportableTodaySteps("2026-11-23", 22_100L));
    }

    @Test
    public void realTimeoutExitsPendingBlocksZeroUploadAndMergesLateSameDayResponse() {
        MemoryStore store = new MemoryStore();
        StepCounterTracker tracker = new StepCounterTracker(store);

        assertTrue(tracker.beginRestoreIfNeeded("2026-11-23", 10_000L));
        tracker.onSensorReading(1000f, "2026-11-23", 10_500L);
        assertEquals(-1, tracker.getTodaySteps("2026-11-23", 44_999L));
        assertEquals(0, store.baselineCommits);

        // 超过 RESTORE_WAIT_TIMEOUT_MS（35s）后退出 pending，不永久卡住本地计步，但禁止把未确认的 0 上报覆盖服务端
        assertEquals(0, tracker.getTodaySteps("2026-11-23", 10_000L + StepCounterTracker.RESTORE_WAIT_TIMEOUT_MS));
        assertEquals(-1, tracker.getReportableTodaySteps("2026-11-23", 10_000L + StepCounterTracker.RESTORE_WAIT_TIMEOUT_MS));
        assertTrue(tracker.isRestoreUnconfirmed());
        assertEquals(1, store.baselineCommits);

        tracker.onSensorReading(1040f, "2026-11-23", 46_000L);
        assertEquals(40, tracker.getTodaySteps("2026-11-23", 46_100L));
        assertEquals(-1, tracker.getReportableTodaySteps("2026-11-23", 46_100L));

        // 同日迟到响应 3200 抵达：与等待期间新增的 40 步安全合并为 3240 并恢复上报（且重复回调幂等）
        tracker.completeServerRestore(3200, "2026-11-23", "2026-11-23", 47_000L);
        assertFalse(tracker.isRestoreUnconfirmed());
        assertEquals(3240, tracker.getTodaySteps("2026-11-23", 47_100L));
        assertEquals(3240, tracker.getReportableTodaySteps("2026-11-23", 47_100L));
        tracker.completeServerRestore(3200, "2026-11-23", "2026-11-23", 47_500L);
        assertEquals(3240, tracker.getTodaySteps("2026-11-23", 47_600L));
    }

    @Test
    public void failedRestoreFallsBackLocallyWithoutZeroUploadAndRetriesAfterBackoff() {
        MemoryStore store = new MemoryStore();
        StepCounterTracker tracker = new StepCounterTracker(store);

        assertTrue(tracker.beginRestoreIfNeeded("2026-11-23", 1_000L));
        tracker.onSensorReading(2000f, "2026-11-23", 1_100L);
        tracker.failServerRestore("2026-11-23", 2_000L);
        assertFalse(tracker.isRestorePending());
        assertTrue(tracker.isRestoreUnconfirmed());
        assertEquals(0, tracker.getTodaySteps("2026-11-23", 2_100L));
        assertEquals(-1, tracker.getReportableTodaySteps("2026-11-23", 2_100L));
        assertFalse(tracker.beginRetryRestoreIfNeeded("2026-11-23", 10_000L));

        // 冷却期后允许后台重试恢复，成功后恢复正常上报
        assertTrue(tracker.beginRetryRestoreIfNeeded("2026-11-23", 2_000L + StepCounterTracker.RESTORE_RETRY_BACKOFF_MS));
        tracker.completeServerRestore(1500, "2026-11-23", "2026-11-23", 63_000L);
        assertFalse(tracker.isRestoreUnconfirmed());
        assertEquals(1500, tracker.getReportableTodaySteps("2026-11-23", 63_100L));
    }

    @Test
    public void crossingFiveAmBoundaryDiscardsPreviousDayRestoreAndResetsOffset() {
        MemoryStore store = new MemoryStore();
        StepCounterTracker tracker = new StepCounterTracker(store);

        assertTrue(tracker.beginRestoreIfNeeded("2026-11-22", 1_000L));
        tracker.onSensorReading(8000f, "2026-11-22", 1_100L);

        // 恢复响应回来时已经跨过凌晨 05:00 进入新逻辑日 2026-11-23：丢弃前日步数且新日可直接确认上报
        tracker.completeServerRestore(9254, "2026-11-22", "2026-11-23", 2_000L);
        assertEquals(0, tracker.getTodaySteps("2026-11-23", 2_100L));
        assertEquals(0, tracker.getReportableTodaySteps("2026-11-23", 2_100L));
        assertEquals("2026-11-23", store.getString(AionPushService.PREF_STEP_RESET_DATE, ""));

        tracker.onSensorReading(8015f, "2026-11-23", 3_000L);
        assertEquals(15, tracker.getTodaySteps("2026-11-23", 3_100L));
        assertEquals(15, tracker.getReportableTodaySteps("2026-11-23", 3_100L));

        // 模拟同日手机重启：传感器归零重记
        tracker.onSensorReading(12f, "2026-11-23", 4_000L);
        assertEquals(27, tracker.getTodaySteps("2026-11-23", 4_100L));
    }
}
