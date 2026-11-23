package com.aion.chat;

/**
 * 步数基线、跨逻辑日（05:00）、手机重启补偿与重装恢复的单入口同步状态机（纯 Java，便于 JVM 单测）。
 */
final class StepCounterTracker {
    static final long RESTORE_WAIT_TIMEOUT_MS = 20_000L;

    interface Store {
        float getFloat(String key, float defaultValue);
        String getString(String key, String defaultValue);
        void commitBaseline(float dayStart, float rebootOffset, float lastKnown, String resetDate);
        void updateLastKnown(float lastKnown);
    }

    private final Store store;
    private float latestCounter = -1f;
    private boolean restorePending = false;
    private long restoreStartedAtMs = 0L;
    private String restoreTargetDate = "";
    private int pendingRestoreSteps = -1;
    private String pendingRestoreDate = "";

    StepCounterTracker(Store store) {
        this.store = store;
    }

    synchronized boolean beginRestoreIfNeeded(String logicalDate, long nowMs) {
        float dayStart = store.getFloat(AionPushService.PREF_STEP_DAY_START, -1f);
        if (dayStart >= 0f) {
            restorePending = false;
            return false;
        }
        restorePending = true;
        restoreStartedAtMs = nowMs;
        restoreTargetDate = logicalDate == null ? "" : logicalDate;
        return true;
    }

    synchronized void completeServerRestore(int steps, String restoredDate, String currentLogicalDate, long nowMs) {
        restorePending = false;
        if (steps > 0 && currentLogicalDate != null && currentLogicalDate.equals(restoredDate)) {
            pendingRestoreSteps = steps;
            pendingRestoreDate = restoredDate;
        } else {
            pendingRestoreSteps = -1;
            pendingRestoreDate = "";
        }
        if (latestCounter >= 0f && currentLogicalDate != null) {
            reconcileLocked(currentLogicalDate, nowMs);
        }
    }

    synchronized void failServerRestore(String currentLogicalDate, long nowMs) {
        restorePending = false;
        if (latestCounter >= 0f && currentLogicalDate != null) {
            reconcileLocked(currentLogicalDate, nowMs);
        }
    }

    synchronized void onSensorReading(float currentCounter, String logicalDate, long nowMs) {
        latestCounter = currentCounter;
        if (logicalDate == null || logicalDate.isEmpty()) {
            return;
        }
        reconcileLocked(logicalDate, nowMs);
    }

    synchronized int getTodaySteps(String logicalDate, long nowMs) {
        if (latestCounter < 0f || logicalDate == null || logicalDate.isEmpty()) {
            return -1;
        }
        float dayStart = store.getFloat(AionPushService.PREF_STEP_DAY_START, -1f);
        if (dayStart < 0f && isRestoreStillWaitingLocked(logicalDate, nowMs)) {
            // 服务端恢复尚在途：返回缺失(-1)，绝不提前写入 0 基线吞掉恢复步数
            return -1;
        }
        reconcileLocked(logicalDate, nowMs);
        dayStart = store.getFloat(AionPushService.PREF_STEP_DAY_START, latestCounter);
        float rebootOffset = store.getFloat(AionPushService.PREF_STEP_REBOOT_OFFSET, 0f);
        int steps = (int) ((latestCounter - dayStart) + rebootOffset);
        return Math.max(steps, 0);
    }

    synchronized boolean isRestorePending() {
        return restorePending;
    }

    synchronized float getLatestCounter() {
        return latestCounter;
    }

    private boolean isRestoreStillWaitingLocked(String logicalDate, long nowMs) {
        if (!restorePending) {
            return false;
        }
        if (!logicalDate.equals(restoreTargetDate)) {
            // 已跨过凌晨 05:00 分界，旧日的恢复结果不再适用
            restorePending = false;
            pendingRestoreSteps = -1;
            pendingRestoreDate = "";
            return false;
        }
        if (nowMs - restoreStartedAtMs >= RESTORE_WAIT_TIMEOUT_MS) {
            restorePending = false;
            return false;
        }
        return true;
    }

    private void reconcileLocked(String logicalDate, long nowMs) {
        if (latestCounter < 0f) {
            return;
        }
        String savedDate = store.getString(AionPushService.PREF_STEP_RESET_DATE, "");
        float dayStart = store.getFloat(AionPushService.PREF_STEP_DAY_START, -1f);
        float lastKnown = store.getFloat(AionPushService.PREF_STEP_LAST_KNOWN, -1f);
        float rebootOffset = store.getFloat(AionPushService.PREF_STEP_REBOOT_OFFSET, 0f);

        if (!logicalDate.equals(savedDate) || dayStart < 0f) {
            if (dayStart < 0f && isRestoreStillWaitingLocked(logicalDate, nowMs)) {
                return;
            }
            float restoreOffset = 0f;
            if (dayStart < 0f && pendingRestoreSteps > 0 && logicalDate.equals(pendingRestoreDate)) {
                restoreOffset = pendingRestoreSteps;
            }
            pendingRestoreSteps = -1;
            pendingRestoreDate = "";
            store.commitBaseline(latestCounter, restoreOffset, latestCounter, logicalDate);
            return;
        }

        // 重启检测：TYPE_STEP_COUNTER 在重启后从 0 重新计数
        if (lastKnown >= 0f && latestCounter < lastKnown) {
            float rescued = Math.max(0f, lastKnown - dayStart);
            float nextOffset = rebootOffset + rescued;
            store.commitBaseline(0f, nextOffset, latestCounter, logicalDate);
            return;
        }

        if (latestCounter != lastKnown) {
            store.updateLastKnown(latestCounter);
        }
    }
}
