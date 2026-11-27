package com.aion.chat;

import org.junit.Test;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Path;
import java.nio.file.Paths;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class LocationPushServiceGuardTest {
    @Test
    public void pushServiceUsesMultiProviderCurrentLocationWithOffMainThreadPosting() throws Exception {
        String source = readSource(
                "app/src/main/java/com/aion/chat/AionPushService.java");

        // Deprecated requestSingleUpdate blocks forever indoors on GPS-only and posted on main thread.
        assertFalse(source.contains("requestSingleUpdate("));
        assertTrue(source.contains("LocationFixPolicy.selectFreshProviders"));
        assertTrue(source.contains("getCurrentLocation("));
        assertTrue(source.contains("locationCallbackExecutor.shutdownNow()"));

        String postMethod = source.substring(
                source.indexOf("private void postLocationToServer(Location loc)"),
                source.indexOf("private synchronized void startRingSyncThread()"));
        assertTrue(postMethod.contains("Looper.getMainLooper()"));
        assertTrue(postMethod.contains("\"sampled_at\""));
        assertTrue(postMethod.contains("\"sent_at\""));
        assertTrue(postMethod.contains("\"step_sampled_at\""));
        assertTrue(postMethod.contains("getReportableTodaySteps("));
        assertTrue(postMethod.contains("beginRetryRestoreIfNeeded("));
        assertTrue(source.contains("new StepCounterTracker("));
        assertTrue(source.contains("PREF_STEP_RESTORE_UNCONFIRMED_DATE"));
        assertTrue(source.contains("callTimeout(StepCounterTracker.RESTORE_HTTP_TIMEOUT_MS"));
        assertTrue(source.contains("readTimeout(StepCounterTracker.RESTORE_HTTP_TIMEOUT_MS"));

        String syncCase = source.substring(
                source.indexOf("case \"request_location_sync\":"),
                source.indexOf("case \"request_step_diag\":"));
        assertTrue(syncCase.contains("requestLocationOnce(true)"));
    }

    private static String readSource(String relativePath) throws Exception {
        Path path = Paths.get(relativePath);
        if (!Files.exists(path)) {
            path = Paths.get("..").resolve(relativePath);
        }
        return new String(Files.readAllBytes(path), StandardCharsets.UTF_8);
    }
}
