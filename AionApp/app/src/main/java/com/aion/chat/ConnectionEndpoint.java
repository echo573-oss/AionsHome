package com.aion.chat;

import java.net.URI;
import java.net.URISyntaxException;
import java.util.Locale;

/** Keeps public and private connection routes isolated. */
final class ConnectionEndpoint {
    static final String CLOUDFLARE_HOST = "chat.example.com";
    static final String CLOUDFLARE_ACCESS_HOST = "cloudflareaccess.com";
    static final String LEGACY_CLOUDFLARE_WS_HOST = "legacy-ws.example.com";
    static final String CLOUDFLARE_PAGE_URL = "https://" + CLOUDFLARE_HOST + "/chat";
    static final String PREF_CLOUDFLARE_URL = "cloudflare_page_url";
    static final String PREF_LAN_HTTPS_URL = "lan_https_page_url";

    private ConnectionEndpoint() {}

    static String normalizePageUrl(String rawUrl) {
        if (rawUrl == null) return null;
        String value = rawUrl.trim();
        try {
            URI uri = new URI(value);
            if (LEGACY_CLOUDFLARE_WS_HOST.equalsIgnoreCase(uri.getHost())) {
                return CLOUDFLARE_PAGE_URL;
            }
        } catch (URISyntaxException ignored) {
            // Preserve invalid input so the existing UI can report it.
        }
        return value;
    }

    static String toWebSocketUrl(String rawUrl) {
        String value = normalizePageUrl(rawUrl);
        if (value == null) return null;
        try {
            URI uri = new URI(value);
            String scheme = uri.getScheme();
            if (scheme == null) return value;
            String wsScheme;
            if ("https".equalsIgnoreCase(scheme) || "wss".equalsIgnoreCase(scheme)) {
                wsScheme = "wss";
            } else if ("http".equalsIgnoreCase(scheme) || "ws".equalsIgnoreCase(scheme)) {
                wsScheme = "ws";
            } else {
                return value;
            }
            return new URI(wsScheme, uri.getUserInfo(), uri.getHost(), uri.getPort(),
                    "/ws", null, null).toString();
        } catch (URISyntaxException ignored) {
            String ws = value.replace("http://", "ws://").replace("https://", "wss://");
            ws = ws.replace("/chat", "/ws");
            return ws.endsWith("/ws") ? ws : ws + "/ws";
        }
    }

    static String parseCloudflarePageUrl(String value) {
        return parseHttpsPageUrl(value);
    }

    static String parseHttpsPageUrl(String value) {
        if (value == null || value.trim().isEmpty()) return null;
        String input = value.trim();
        try {
            URI uri = new URI(input.contains("://") ? input : "https://" + input);
            String host = uri.getHost();
            if (!"https".equalsIgnoreCase(uri.getScheme())
                    || !isDefaultHttpsPort(uri) || uri.getRawUserInfo() != null
                    || uri.getRawQuery() != null || uri.getRawFragment() != null
                    || !("/".equals(canonicalPath(uri.getRawPath()))
                            || "/chat".equals(canonicalPath(uri.getRawPath())))
                    || host == null || isCloudflareAccessHost(host)
                    || !host.matches("(?i)(?=.{1,253}$)(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\\.)+[a-z](?:[a-z0-9-]{0,61}[a-z0-9])?")) {
                return null;
            }
            return "https://" + host.toLowerCase(Locale.ROOT) + "/chat";
        } catch (URISyntaxException ignored) {
            return null;
        }
    }

    static String resolveCloudflarePageUrl(String savedUrl, String presetHost) {
        String saved = parseCloudflarePageUrl(savedUrl);
        return saved != null ? saved : parseCloudflarePageUrl(presetHost);
    }

    private static boolean isDefaultHttpsPort(URI uri) {
        return uri.getPort() == -1 || uri.getPort() == 443;
    }

    static boolean isCloudflareAccessHost(String host) {
        if (host == null) return false;
        String normalized = host.toLowerCase(Locale.ROOT);
        return CLOUDFLARE_ACCESS_HOST.equals(normalized)
                || normalized.endsWith("." + CLOUDFLARE_ACCESS_HOST);
    }

    static boolean isCloudflareUrl(String rawUrl, String configuredPageUrl) {
        return cloudflareCookieUrl(rawUrl, configuredPageUrl) != null;
    }

    static boolean isPairedLanUrl(String rawUrl, String configuredLanPageUrl) {
        return cloudflareCookieUrl(rawUrl, configuredLanPageUrl) != null;
    }

    static boolean hasLanSessionCookie(String headers) {
        if (headers == null) return false;
        for (String cookie : headers.split(";")) {
            if (cookie.trim().matches("aion_lan_session=[A-Za-z0-9_-]{43}")) return true;
        }
        return false;
    }

    // 只从明确设置的 HTTPS 源站读取 Access cookie，局域网、Tailscale 和相似域名不共用。
    static String cloudflareCookieUrl(String rawUrl, String configuredPageUrl) {
        if (rawUrl == null || configuredPageUrl == null) return null;
        try {
            URI request = new URI(rawUrl);
            URI configured = new URI(configuredPageUrl);
            String scheme = request.getScheme();
            String host = configured.getHost();
            if (host != null && host.equalsIgnoreCase(request.getHost())
                    && "https".equalsIgnoreCase(configured.getScheme())
                    && configured.getRawUserInfo() == null && isDefaultHttpsPort(configured)
                    && ("https".equalsIgnoreCase(scheme) || "wss".equalsIgnoreCase(scheme))
                    && request.getRawUserInfo() == null && isDefaultHttpsPort(request)) {
                return "https://" + host + "/";
            }
        } catch (URISyntaxException ignored) {
            // 格式不合法的 URL 不参与 Access 登录流程。
        }
        return null;
    }

    static boolean isCloudflareAccessUrl(String rawUrl) {
        if (rawUrl == null) return false;
        try {
            URI uri = new URI(rawUrl);
            return "https".equalsIgnoreCase(uri.getScheme())
                    && isDefaultHttpsPort(uri)
                    && uri.getRawUserInfo() == null
                    && isCloudflareAccessHost(uri.getHost());
        } catch (URISyntaxException ignored) {
            return false;
        }
    }

    static boolean shouldBypassCloudflareMainDocument(
            String targetUrl, String requestUrl, boolean mainFrame, String configuredPageUrl) {
        if (!mainFrame || !isCloudflareUrl(targetUrl, configuredPageUrl)
                || !isCloudflareUrl(requestUrl, configuredPageUrl)) {
            return false;
        }
        try {
            URI target = new URI(targetUrl);
            URI request = new URI(requestUrl);
            return canonicalPath(target.getPath()).equals(canonicalPath(request.getPath()));
        } catch (URISyntaxException ignored) {
            return false;
        }
    }

    private static String canonicalPath(String path) {
        if (path == null || path.isEmpty()) return "/";
        if (path.length() > 1 && path.endsWith("/")) {
            return path.substring(0, path.length() - 1);
        }
        return path;
    }

    static boolean hasCloudflareAccessCookie(String cookieHeader) {
        if (cookieHeader == null || cookieHeader.trim().isEmpty()) return false;
        for (String part : cookieHeader.split(";")) {
            int equals = part.indexOf('=');
            String name = equals >= 0 ? part.substring(0, equals).trim() : part.trim();
            if ("CF_Authorization".equals(name) && equals >= 0
                    && !part.substring(equals + 1).trim().isEmpty()) return true;
        }
        return false;
    }

    static boolean isAllowedContentHost(String host, String currentPageUrl) {
        if (host == null) return false;
        if ("localhost".equalsIgnoreCase(host)
                || "127.0.0.1".equals(host)) {
            return true;
        }
        try {
            String targetHost = new URI(currentPageUrl).getHost();
            return targetHost != null && targetHost.equalsIgnoreCase(host);
        } catch (Exception ignored) {
            return false;
        }
    }

    static String offlineOrigin(String rawUrl) {
        if (rawUrl == null || rawUrl.trim().isEmpty()) return "";
        try {
            URI uri = new URI(rawUrl.trim());
            String scheme = uri.getScheme();
            String host = uri.getHost();
            if (host == null || scheme == null) return "";
            String lowerScheme = scheme.toLowerCase(Locale.ROOT);
            int port = uri.getPort();
            if (port < 0) {
                if ("https".equals(lowerScheme)) port = 443;
                else if ("http".equals(lowerScheme)) port = 80;
                else return "";
            } else if (!("http".equals(lowerScheme) || "https".equals(lowerScheme))) {
                return "";
            }
            return lowerScheme + "://" + host.toLowerCase(Locale.ROOT) + ":" + port;
        } catch (Exception ignored) {
            return "";
        }
    }

    static String offlineArchiveKey(String rawUrl, String configuredCloudflareUrl, String pairedLanUrl) {
        String origin = offlineOrigin(rawUrl);
        if (origin.isEmpty()) return "";
        // 本机配置的同一小家入口（局域网 / 内网 HTTPS / Cloudflare / Tailscale）共用同一份离线副本。
        for (String route : new String[]{
                LauncherActivity.URL_HOME,
                CLOUDFLARE_PAGE_URL,
                LauncherActivity.URL_OUTDOOR,
                configuredCloudflareUrl,
                pairedLanUrl}) {
            if (route != null && !route.isEmpty() && origin.equals(offlineOrigin(route))) {
                return "builtin-home";
            }
        }
        return origin;
    }

    static String normalizeBoundArchiveKey(String boundKey, String configuredCloudflareUrl, String pairedLanUrl) {
        if (boundKey == null || boundKey.isEmpty() || "builtin-home".equals(boundKey)) {
            return boundKey == null ? "" : boundKey;
        }
        String mapped = offlineArchiveKey(boundKey, configuredCloudflareUrl, pairedLanUrl);
        return mapped.isEmpty() ? boundKey : mapped;
    }
}
