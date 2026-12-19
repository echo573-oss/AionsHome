package com.aion.chat;

import org.junit.Test;

import static org.junit.Assert.assertEquals;
import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertNull;
import static org.junit.Assert.assertTrue;

public class ConnectionEndpointTest {
    private static final String CONFIGURED_URL = "https://family.example.net/chat";
    @Test
    public void pairedLanUsesConfiguredHttpsOriginAndExactSessionCookie() {
        String lan = ConnectionEndpoint.parseHttpsPageUrl("lan.example.test");
        assertEquals("https://lan.example.test/chat", lan);
        assertTrue(ConnectionEndpoint.isPairedLanUrl("https://lan.example.test/device-access", lan));
        assertFalse(ConnectionEndpoint.isPairedLanUrl("http://lan.example.test/chat", lan));
        assertFalse(ConnectionEndpoint.isPairedLanUrl("https://another.example.test/chat", lan));
        String token = "abcdefghijklmnopqrstuvwxyz0123456789abcdefg";
        assertTrue(ConnectionEndpoint.hasLanSessionCookie("theme=dark; aion_lan_session=" + token));
        assertFalse(ConnectionEndpoint.hasLanSessionCookie("aion_security_device=" + token));
    }
    @Test
    public void migratesLegacyCloudflareHost() {
        assertEquals(ConnectionEndpoint.CLOUDFLARE_PAGE_URL,
                ConnectionEndpoint.normalizePageUrl("https://legacy-ws.example.com/chat"));
        assertEquals("wss://chat.example.com/ws",
                ConnectionEndpoint.toWebSocketUrl("wss://legacy-ws.example.com/ws"));
    }

    @Test
    public void buildsCloudflareWebSocketOnProtectedHost() {
        assertEquals("wss://family.example.net/ws",
                ConnectionEndpoint.toWebSocketUrl(CONFIGURED_URL));
        assertTrue(ConnectionEndpoint.isCloudflareUrl(CONFIGURED_URL, CONFIGURED_URL));
    }

    @Test
    public void acceptsOnlyExplicitHttpsHomeAddressesWithNoCredentialsOrOptions() {
        assertEquals(CONFIGURED_URL, ConnectionEndpoint.parseCloudflarePageUrl(" Family.example.net "));
        assertEquals(CONFIGURED_URL, ConnectionEndpoint.parseCloudflarePageUrl(
                "https://family.example.net:443/chat/"));
        String[] invalid = { "http://family.example.net", "https://family.example.net:8080",
                "https://name:password@family.example.net", "https://family.example.net/?token=x",
                "https://family.example.net/#chat", "https://family.example.net/other",
                "127.0.0.1", "localhost", "team.cloudflareaccess.com" };
        for (String value : invalid) assertNull(value, ConnectionEndpoint.parseCloudflarePageUrl(value));
    }

    @Test
    public void userSettingOverridesLocalApkPresetAndDoesNotNeedHardCodedHost() {
        assertEquals(CONFIGURED_URL,
                ConnectionEndpoint.resolveCloudflarePageUrl(null, "family.example.net"));
        assertEquals("https://different.example.net/chat",
                ConnectionEndpoint.resolveCloudflarePageUrl("different.example.net", "family.example.net"));
        assertNull(ConnectionEndpoint.resolveCloudflarePageUrl(null, ""));
    }

    @Test
    public void pushCookieIsLookedUpOnlyOnTheSelectedProtectedHttpsOrigin() {
        assertEquals("https://family.example.net/",
                ConnectionEndpoint.cloudflareCookieUrl("wss://family.example.net/ws", CONFIGURED_URL));
        for (String url : new String[] { "ws://family.example.net/ws",
                "wss://family.example.net.evil.example/ws", "wss://family.example.net:8443/ws",
                "wss://other.example.net/ws", "wss://family.example.net@other.example.net/ws",
                "ws://100.64.0.1:8080/ws", "ws://192.168.1.100:8080/ws" }) {
            assertNull(url, ConnectionEndpoint.cloudflareCookieUrl(url, CONFIGURED_URL));
        }
        assertNull(ConnectionEndpoint.cloudflareCookieUrl("wss://family.example.net/ws", null));
    }

    @Test
    public void preservesTailscaleAndLanRoutes() {
        assertEquals("ws://100.64.0.1:8080/ws",
                ConnectionEndpoint.toWebSocketUrl("http://100.64.0.1:8080/chat"));
        assertEquals("ws://192.168.1.100:8080/ws",
                ConnectionEndpoint.toWebSocketUrl("http://192.168.1.100:8080/chat"));
        assertFalse(ConnectionEndpoint.isCloudflareUrl("http://100.64.0.1:8080/chat", CONFIGURED_URL));
    }

    @Test
    public void recognizesOnlyExactCloudflareAccessCookieName() {
        assertTrue(ConnectionEndpoint.hasCloudflareAccessCookie(
                "session=one; CF_Authorization=token; theme=dark"));
        assertFalse(ConnectionEndpoint.hasCloudflareAccessCookie(
                "NotCF_Authorization=token; session=one"));
        assertFalse(ConnectionEndpoint.hasCloudflareAccessCookie("CF_Authorization=; theme=dark"));
        assertFalse(ConnectionEndpoint.hasCloudflareAccessCookie(null));
    }

    @Test
    public void recognizesOnlyCloudflareAccessDomainBoundaries() {
        assertTrue(ConnectionEndpoint.isCloudflareAccessHost("cloudflareaccess.com"));
        assertTrue(ConnectionEndpoint.isCloudflareAccessHost(
                "super-paper-137a.cloudflareaccess.com"));
        assertFalse(ConnectionEndpoint.isCloudflareAccessHost(
                "cloudflareaccess.com.evil.example"));
        assertFalse(ConnectionEndpoint.isCloudflareAccessHost(
                "evilcloudflareaccess.com"));
        assertFalse(ConnectionEndpoint.isCloudflareAccessHost(null));
        assertFalse(ConnectionEndpoint.isCloudflareAccessUrl(
                "http://team.cloudflareaccess.com/cdn-cgi/access/login"));
    }

    @Test
    public void bypassesOnlyProtectedCloudflareMainDocument() {
        assertTrue(ConnectionEndpoint.shouldBypassCloudflareMainDocument(
                CONFIGURED_URL, CONFIGURED_URL, true, CONFIGURED_URL));
        assertFalse(ConnectionEndpoint.shouldBypassCloudflareMainDocument(
                CONFIGURED_URL, "https://family.example.net/static/chatroom.css", false, CONFIGURED_URL));
        assertFalse(ConnectionEndpoint.shouldBypassCloudflareMainDocument(
                "http://100.64.0.1:8080/chat",
                "http://100.64.0.1:8080/chat", true, CONFIGURED_URL));
        assertFalse(ConnectionEndpoint.shouldBypassCloudflareMainDocument(
                CONFIGURED_URL, "https://family.example.net.evil.example/chat", true, CONFIGURED_URL));
    }

    @Test
    public void allowsOnlyExactSelectedContentHost() {
        String tailscalePage = "http://100.64.0.1:8080/chat";
        assertTrue(ConnectionEndpoint.isAllowedContentHost("100.64.0.1", tailscalePage));
        assertTrue(ConnectionEndpoint.isAllowedContentHost("chat.example.com",
                ConnectionEndpoint.CLOUDFLARE_PAGE_URL));
        assertFalse(ConnectionEndpoint.isAllowedContentHost("family.example.net", tailscalePage));
        assertFalse(ConnectionEndpoint.isAllowedContentHost(
                "100.64.0.1.evil.example", tailscalePage));
        assertFalse(ConnectionEndpoint.isAllowedContentHost(
                "evil192.168.1.100.example", "http://192.168.1.100:8080/chat"));
    }

    @Test
    public void configuredCloudflareAndPairedLanShareOfflineArchiveKey() {
        String cf = "https://family.example.net/chat";
        String lan = "https://lan.example.test/chat";
        assertEquals("builtin-home", ConnectionEndpoint.offlineArchiveKey(LauncherActivity.URL_HOME, cf, lan));
        assertEquals("builtin-home", ConnectionEndpoint.offlineArchiveKey(LauncherActivity.URL_OUTDOOR, cf, lan));
        assertEquals("builtin-home", ConnectionEndpoint.offlineArchiveKey(cf, cf, lan));
        assertEquals("builtin-home", ConnectionEndpoint.offlineArchiveKey(lan, cf, lan));
        assertEquals("builtin-home", ConnectionEndpoint.normalizeBoundArchiveKey("https://family.example.net:443", cf, lan));
        assertEquals("builtin-home", ConnectionEndpoint.normalizeBoundArchiveKey("https://lan.example.test:443", cf, lan));
        assertEquals("https://other.example.org:443",
                ConnectionEndpoint.offlineArchiveKey("https://other.example.org/chat", cf, lan));
        assertEquals("https://other.example.org:443",
                ConnectionEndpoint.normalizeBoundArchiveKey("https://other.example.org:443", cf, lan));
    }
}
