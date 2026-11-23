package com.aion.chat;

import com.aion.chat.LocationFixPolicy.LocationSample;

import org.junit.Test;

import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNotNull;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

public class LocationFixPolicyTest {
    @Test
    public void selectFreshProvidersIncludesFusedNetworkAndGpsOnAndroid12Plus() {
        Set<String> enabled = new HashSet<>(Arrays.asList("gps", "network", "fused", "passive"));
        List<String> selected = LocationFixPolicy.selectFreshProviders(true, true, enabled, 34);
        assertEquals(Arrays.asList("fused", "network", "gps"), selected);
    }

    @Test
    public void selectFreshProvidersSkipsFusedBelowApi31AndGpsWithoutFinePermission() {
        Set<String> enabled = new HashSet<>(Arrays.asList("gps", "network", "fused"));
        assertEquals(
                Arrays.asList("network", "gps"),
                LocationFixPolicy.selectFreshProviders(true, true, enabled, 30));
        assertEquals(
                Arrays.asList("fused", "network"),
                LocationFixPolicy.selectFreshProviders(false, true, enabled, 34));
        assertTrue(LocationFixPolicy.selectFreshProviders(false, false, enabled, 34).isEmpty());
    }

    @Test
    public void pickBestCandidateIgnoresStaleAndZeroSamplesAndPrefersAccuracyInWindow() {
        long now = 1_795_410_000_000L;
        LocationSample zero = new LocationSample("network", 0.0, 0.0, 10f, now - 1_000L);
        LocationSample stale = new LocationSample("gps", 30.28, 120.05, 5f, now - 15 * 60_000L);
        LocationSample coarseRecent = new LocationSample("network", 30.29, 120.06, 80f, now - 10_000L);
        LocationSample fineInWindow = new LocationSample("gps", 30.289, 120.058, 12f, now - 30_000L);

        LocationSample picked = LocationFixPolicy.pickBestCandidate(
                Arrays.asList(zero, stale, coarseRecent, fineInWindow),
                now,
                LocationFixPolicy.FRESH_CACHE_MAX_AGE_MS);
        assertNotNull(picked);
        assertEquals("gps", picked.provider);
        assertEquals(12f, picked.accuracyMeters, 0.01f);

        LocationSample muchNewer = new LocationSample("network", 30.30, 120.07, 45f, now - 5_000L);
        LocationSample olderGps = new LocationSample("gps", 30.289, 120.058, 12f, now - 90_000L);
        LocationSample pickedNewer = LocationFixPolicy.pickBestCandidate(
                Arrays.asList(olderGps, muchNewer),
                now,
                LocationFixPolicy.FRESH_CACHE_MAX_AGE_MS);
        assertNotNull(pickedNewer);
        assertEquals("network", pickedNewer.provider);

        assertNull(LocationFixPolicy.pickBestCandidate(
                Collections.singletonList(stale),
                now,
                LocationFixPolicy.FALLBACK_CACHE_MAX_AGE_MS));
    }

    @Test
    public void isBetterFreshFixPrefersGpsUnlessGpsIsFarWorseThanNonGps() {
        long now = 1_795_410_000_000L;
        LocationSample networkGood = new LocationSample("network", 30.29, 120.06, 20f, now);
        LocationSample gpsGreat = new LocationSample("gps", 30.289, 120.058, 15f, now);
        LocationSample gpsPoor = new LocationSample("gps", 30.289, 120.058, 120f, now);

        assertTrue(LocationFixPolicy.isBetterFreshFix(gpsGreat, networkGood));
        assertFalse(LocationFixPolicy.isBetterFreshFix(networkGood, gpsGreat));

        assertFalse(LocationFixPolicy.isBetterFreshFix(gpsPoor, networkGood));
        assertTrue(LocationFixPolicy.isBetterFreshFix(networkGood, gpsPoor));
    }

    @Test
    public void shouldAcceptImmediatelyFollowsAccuracyAndGpsPendingRules() {
        long now = 1_795_410_000_000L;
        LocationSample net22 = new LocationSample("network", 30.29, 120.06, 22f, now);
        LocationSample net80 = new LocationSample("network", 30.29, 120.06, 80f, now);
        LocationSample gps50 = new LocationSample("gps", 30.29, 120.06, 50f, now);

        assertFalse(LocationFixPolicy.shouldAcceptImmediately(null, true));
        assertTrue(LocationFixPolicy.shouldAcceptImmediately(net22, true));
        assertFalse(LocationFixPolicy.shouldAcceptImmediately(net80, true));
        assertTrue(LocationFixPolicy.shouldAcceptImmediately(net80, false));
        assertTrue(LocationFixPolicy.shouldAcceptImmediately(gps50, true));
    }

    @Test
    public void shouldWakeForStaleHeartbeatMatchesIntervalBoundary() {
        long now = 1_795_410_000_000L;
        long interval = 10 * 60_000L;
        assertTrue(LocationFixPolicy.shouldWakeForStaleHeartbeat(0L, now, interval));
        assertFalse(LocationFixPolicy.shouldWakeForStaleHeartbeat(now - interval + 1_000L, now, interval));
        assertTrue(LocationFixPolicy.shouldWakeForStaleHeartbeat(now - interval, now, interval));
    }
}
