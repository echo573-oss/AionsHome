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
    public void hungRestoreRequestTimesOutGracefullyAndReconciles() {
        MemoryStore store = new MemoryStore();
        StepCounterTracker tracker = new StepCounterTracker(store);

        assertTrue(tracker.beginRestoreIfNeeded("2026-11-23", 10_000L));
        tracker.onSensorReading(1000f, "2026-11-23", 10_500L);
        assertEquals(-1, tracker.getTodaySteps("2026-11-23", 29_999L));
        assertEquals(0, store.baselineCommits);

        // 超过 RESTORE_WAIT_TIMEOUT_MS 后退避恢复正常基线，不再永久卡住
        assertEquals(0, tracker.getTodaySteps("2026-11-23", 10_000L + StepCounterTracker.RESTORE_WAIT_TIMEOUT_MS));
        assertEquals(1, store.baselineCommits);
        tracker.onSensorReading(1040f, "2026-11-23", 31_000L);
        assertEquals(40, tracker.getTodaySteps("2026-11-23", 31_100L));
    }

    @Test
    public void crossingFiveAmBoundaryDiscardsPreviousDayRestoreAndResetsOffset() {
        MemoryStore store = new MemoryStore();
        StepCounterTracker tracker = new StepCounterTracker(store);

        assertTrue(tracker.beginRestoreIfNeeded("2026-11-22", 1_000L));
        tracker.onSensorReading(8000f, "2026-11-22", 1_100L);

        // 恢复响应回来时已经跨过凌晨 05:00 进入新逻辑日 2026-11-23
        tracker.completeServerRestore(9254, "2026-11-22", "2026-11-23", 2_000L);
        assertEquals(0, tracker.getTodaySteps("2026-11-23", 2_100L));
        assertEquals("2026-11-23", store.getString(AionPushService.PREF_STEP_RESET_DATE, ""));

        tracker.onSensorReading(8015f, "2026-11-23", 3_000L);
        assertEquals(15, tracker.getTodaySteps("2026-11-23", 3_100L));

        // 模拟同日手机重启：传感器归零重记
        tracker.onSensorReading(12f, "2026-11-23", 4_000L);
        assertEquals(27, tracker.getTodaySteps("2026-11-23", 4_100L));
    }
}
