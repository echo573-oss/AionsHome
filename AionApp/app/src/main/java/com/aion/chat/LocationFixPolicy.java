package com.aion.chat;

import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.Set;

/**
 * 后台定位候选选择、超时宽限与过期唤醒策略（纯 Java，便于 JVM 单测）。
 */
final class LocationFixPolicy {
    static final String PROVIDER_GPS = "gps";
    static final String PROVIDER_NETWORK = "network";
    static final String PROVIDER_FUSED = "fused";
    static final String PROVIDER_PASSIVE = "passive";

    static final long FRESH_CACHE_MAX_AGE_MS = 2 * 60_000L;
    static final long FALLBACK_CACHE_MAX_AGE_MS = 10 * 60_000L;
    static final long FRESH_FIX_TIMEOUT_MS = 12_000L;
    static final long GPS_GRACE_WINDOW_MS = 2_500L;
    static final float HIGH_ACCURACY_THRESHOLD_METERS = 25f;
    static final long SAME_TIME_WINDOW_MS = 60_000L;
    private static final float POOR_GPS_ACCURACY_METERS = HIGH_ACCURACY_THRESHOLD_METERS * 2.0f;

    private LocationFixPolicy() {}

    static final class LocationSample {
        final String provider;
        final double lat;
        final double lng;
        final float accuracyMeters;
        final long timeMs;

        LocationSample(String provider, double lat, double lng, float accuracyMeters, long timeMs) {
            this.provider = provider;
            this.lat = lat;
            this.lng = lng;
            this.accuracyMeters = accuracyMeters;
            this.timeMs = timeMs;
        }
    }

    static boolean isValidSample(LocationSample s) {
        if (s == null) return false;
        if (Double.isNaN(s.lat) || Double.isInfinite(s.lat)) return false;
        if (Double.isNaN(s.lng) || Double.isInfinite(s.lng)) return false;
        if (Math.abs(s.lat) > 90.0 || Math.abs(s.lng) > 180.0) return false;
        return !(s.lat == 0.0 && s.lng == 0.0);
    }

    static List<String> selectFreshProviders(
            boolean hasFine,
            boolean hasCoarse,
            Set<String> enabledProviders,
            int sdkInt) {
        if ((!hasFine && !hasCoarse) || enabledProviders == null || enabledProviders.isEmpty()) {
            return Collections.emptyList();
        }
        List<String> selected = new ArrayList<>(3);
        if (sdkInt >= 31 && enabledProviders.contains(PROVIDER_FUSED)) {
            selected.add(PROVIDER_FUSED);
        }
        if (enabledProviders.contains(PROVIDER_NETWORK)) {
            selected.add(PROVIDER_NETWORK);
        }
        if (hasFine && enabledProviders.contains(PROVIDER_GPS)) {
            selected.add(PROVIDER_GPS);
        }
        return selected;
    }

    static LocationSample pickBestCandidate(
            List<LocationSample> samples,
            long nowMs,
            long maxAgeMs) {
        if (samples == null || samples.isEmpty()) return null;
        LocationSample best = null;
        for (LocationSample candidate : samples) {
            if (!isValidSample(candidate)) continue;
            long age = Math.max(0L, nowMs - candidate.timeMs);
            if (age > maxAgeMs) continue;
            if (best == null || isBetterCacheCandidate(candidate, best)) {
                best = candidate;
            }
        }
        return best;
    }

    static boolean isBetterFreshFix(LocationSample candidate, LocationSample currentBest) {
        boolean candValid = isValidSample(candidate);
        boolean bestValid = isValidSample(currentBest);
        if (!candValid) return false;
        if (!bestValid) return true;

        boolean candGps = PROVIDER_GPS.equals(candidate.provider);
        boolean bestGps = PROVIDER_GPS.equals(currentBest.provider);
        if (candGps != bestGps) {
            LocationSample gpsSample = candGps ? candidate : currentBest;
            LocationSample otherSample = candGps ? currentBest : candidate;
            boolean nonGpsFarBetter = hasValidAccuracy(gpsSample.accuracyMeters)
                    && hasValidAccuracy(otherSample.accuracyMeters)
                    && gpsSample.accuracyMeters > POOR_GPS_ACCURACY_METERS
                    && gpsSample.accuracyMeters > otherSample.accuracyMeters * 2.0f;
            return candGps ? !nonGpsFarBetter : nonGpsFarBetter;
        }

        return compareSameTier(candidate, currentBest) > 0;
    }

    static boolean shouldAcceptImmediately(LocationSample bestSoFar, boolean gpsStillPending) {
        if (!isValidSample(bestSoFar)) return false;
        if (!gpsStillPending) return true;
        if (PROVIDER_GPS.equals(bestSoFar.provider)) return true;
        return hasValidAccuracy(bestSoFar.accuracyMeters)
                && bestSoFar.accuracyMeters <= HIGH_ACCURACY_THRESHOLD_METERS;
    }

    static boolean shouldWakeForStaleHeartbeat(long lastPostTimeMs, long nowMs, long intervalMs) {
        return lastPostTimeMs <= 0L || (nowMs - lastPostTimeMs) >= intervalMs;
    }

    private static boolean isBetterCacheCandidate(LocationSample candidate, LocationSample best) {
        if (Math.abs(candidate.timeMs - best.timeMs) <= SAME_TIME_WINDOW_MS) {
            int accCmp = compareAccuracy(candidate.accuracyMeters, best.accuracyMeters);
            if (accCmp != 0) return accCmp > 0;
            boolean candGps = PROVIDER_GPS.equals(candidate.provider);
            boolean bestGps = PROVIDER_GPS.equals(best.provider);
            if (candGps != bestGps) return candGps;
            return candidate.timeMs > best.timeMs;
        }
        return candidate.timeMs > best.timeMs;
    }

    private static int compareSameTier(LocationSample candidate, LocationSample currentBest) {
        int accCmp = compareAccuracy(candidate.accuracyMeters, currentBest.accuracyMeters);
        if (accCmp != 0) return accCmp;
        return Long.compare(candidate.timeMs, currentBest.timeMs);
    }

    private static int compareAccuracy(float candidateAcc, float bestAcc) {
        boolean candHasAcc = hasValidAccuracy(candidateAcc);
        boolean bestHasAcc = hasValidAccuracy(bestAcc);
        if (candHasAcc != bestHasAcc) {
            return candHasAcc ? 1 : -1;
        }
        if (candHasAcc) {
            // 数值越小代表定位越精准
            return Float.compare(bestAcc, candidateAcc);
        }
        return 0;
    }

    private static boolean hasValidAccuracy(float accuracyMeters) {
        return accuracyMeters > 0f && !Float.isNaN(accuracyMeters) && !Float.isInfinite(accuracyMeters);
    }
}
