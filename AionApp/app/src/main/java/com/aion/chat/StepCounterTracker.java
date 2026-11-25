package com.aion.chat;

/**
 * 步数基线、跨逻辑日（05:00）、手机重启补偿与重装恢复的单入口同步状态机（纯 Java，便于 JVM 单测）。
 */
final class StepCounterTracker {
    static final long RESTORE_HTTP_TIMEOUT_MS = 30_000L;
    static final long RESTORE_WAIT_TIMEOUT_MS = 35_000L;
    static final long RESTORE_RETRY_BACKOFF_MS = 60_000L;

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
    private float pendingInitialCounter = -1f;
    private boolean restoreUnconfirmed = false;
    private String unconfirmedDate = "";
    private long lastRestoreFailureMs = 0L;

    StepCounterTracker(Store store) {
        this.store = store;
    }

    synchronized boolean beginRestoreIfNeeded(String logicalDate, long nowMs) {
        float dayStart = store.getFloat(AionPushService.PREF_STEP_DAY_START, -1f);
        if (dayStart >= 0f || logicalDate == null || logicalDate.isEmpty()) {
            restorePending = false;
            return false;
        }
        restorePending = true;
        restoreStartedAtMs = nowMs;
        restoreTargetDate = logicalDate;
        pendingInitialCounter = latestCounter;
        restoreUnconfirmed = false;
        unconfirmedDate = "";
        return true;
    }

    synchronized boolean beginRetryRestoreIfNeeded(String logicalDate, long nowMs) {
        if (logicalDate == null || logicalDate.isEmpty() || restorePending) {
            return false;
        }
        if (restoreUnconfirmed && logicalDate.equals(unconfirmedDate)
                && (nowMs - lastRestoreFailureMs >= RESTORE_RETRY_BACKOFF_MS)) {
            restorePending = true;
            restoreStartedAtMs = nowMs;
            restoreTargetDate = logicalDate;
            return true;
        }
        return false;
    }

    synchronized void completeServerRestore(int steps, String restoredDate, String currentLogicalDate, long nowMs) {
        restorePending = false;
        boolean sameDayValid = currentLogicalDate != null
                && !currentLogicalDate.isEmpty()
                && currentLogicalDate.equals(restoredDate);

        float dayStart = store.getFloat(AionPushService.PREF_STEP_DAY_START, -1f);
        String savedDate = store.getString(AionPushService.PREF_STEP_RESET_DATE, "");

        if (dayStart >= 0f && currentLogicalDate != null && currentLogicalDate.equals(savedDate)) {
            // 此前因超时或断网已写本地兜底基线：收到同日迟到结果时只安全合并一次，否则保持幂等
            if (restoreUnconfirmed && currentLogicalDate.equals(unconfirmedDate)) {
                if (sameDayValid && steps > 0) {
                    float rebootOffset = store.getFloat(AionPushService.PREF_STEP_REBOOT_OFFSET, 0f);
                    float lastKnown = store.getFloat(AionPushService.PREF_STEP_LAST_KNOWN, latestCounter);
                    store.commitBaseline(
                            dayStart,
                            rebootOffset + steps,
                            lastKnown >= 0f ? lastKnown : latestCounter,
                            currentLogicalDate);
                }
                restoreUnconfirmed = false;
                unconfirmedDate = "";
            }
            return;
        }

        restoreUnconfirmed = false;
        unconfirmedDate = "";
        if (sameDayValid && steps > 0) {
            pendingRestoreSteps = steps;
            pendingRestoreDate = restoredDate;
        } else {
            pendingRestoreSteps = -1;
            pendingRestoreDate = "";
        }
        if (latestCounter >= 0f && currentLogicalDate != null && !currentLogicalDate.isEmpty()) {
            reconcileLocked(currentLogicalDate, nowMs);
        }
    }

    synchronized void failServerRestore(String currentLogicalDate, long nowMs) {
        restorePending = false;
        restoreUnconfirmed = true;
        unconfirmedDate = currentLogicalDate == null ? "" : currentLogicalDate;
        lastRestoreFailureMs = nowMs;
        if (latestCounter >= 0f && currentLogicalDate != null && !currentLogicalDate.isEmpty()) {
            reconcileLocked(currentLogicalDate, nowMs);
        }
    }

    synchronized void onSensorReading(float currentCounter, String logicalDate, long nowMs) {
        latestCounter = currentCounter;
        if (restorePending && logicalDate != null && logicalDate.equals(restoreTargetDate)) {
            if (pendingInitialCounter < 0f || currentCounter < pendingInitialCounter) {
                pendingInitialCounter = currentCounter;
            }
        }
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

    synchronized int getReportableTodaySteps(String logicalDate, long nowMs) {
        int steps = getTodaySteps(logicalDate, nowMs);
        if (steps < 0) {
            return -1;
        }
        // 恢复尚未被服务端确认（超时或断网后退回本地计步）：严禁向服务端上报未确认的 0 覆盖当天历史步数
        if (restoreUnconfirmed && logicalDate.equals(unconfirmedDate)) {
            return -1;
        }
        return steps;
    }

    synchronized boolean isRestorePending() {
        return restorePending;
    }

    synchronized boolean isRestoreUnconfirmed() {
        return restoreUnconfirmed;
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
            pendingInitialCounter = -1f;
            restoreUnconfirmed = false;
            unconfirmedDate = "";
            return false;
        }
        if (nowMs - restoreStartedAtMs >= RESTORE_WAIT_TIMEOUT_MS) {
            restorePending = false;
            restoreUnconfirmed = true;
            unconfirmedDate = logicalDate;
            lastRestoreFailureMs = nowMs;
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
            if (!logicalDate.equals(unconfirmedDate)) {
                restoreUnconfirmed = false;
                unconfirmedDate = "";
            }
            if (dayStart < 0f && isRestoreStillWaitingLocked(logicalDate, nowMs)) {
                return;
            }
            float restoreOffset = 0f;
            if (dayStart < 0f && pendingRestoreSteps > 0 && logicalDate.equals(pendingRestoreDate)) {
                restoreOffset = pendingRestoreSteps;
            }
            float baselineStart = (dayStart < 0f
                    && pendingInitialCounter >= 0f
                    && logicalDate.equals(restoreTargetDate)
                    && pendingInitialCounter <= latestCounter)
                    ? pendingInitialCounter
                    : latestCounter;
            pendingRestoreSteps = -1;
            pendingRestoreDate = "";
            pendingInitialCounter = -1f;
            restoreTargetDate = "";
            store.commitBaseline(baselineStart, restoreOffset, latestCounter, logicalDate);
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
