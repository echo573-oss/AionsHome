package com.aion.chat;

final class PushServiceStartPolicy {
    static final String ACTION_SET_FOREGROUND = "set_foreground";
    static final String PREF_LAST_ACTIVE_URL = "last_active_url";

    private PushServiceStartPolicy() {}

    static boolean canReturnAfterLightweightAction(
            String action,
            String serverUrl,
            boolean heartbeatAlive
    ) {
        if (ACTION_SET_FOREGROUND.equals(action)
                || AionPushService.ACTION_REFRESH_CLOUDFLARE_AUTH.equals(action)) {
            return hasText(serverUrl) && heartbeatAlive;
        }
        return true;
    }

    static String chooseFallbackPageUrl(
            String lastActiveUrl,
            String rememberedUrl,
            String defaultUrl
    ) {
        if (hasText(lastActiveUrl)) return lastActiveUrl.trim();
        if (hasText(rememberedUrl)) return rememberedUrl.trim();
        return defaultUrl;
    }

    static String keepAliveText(boolean connected) {
        return connected ? "在线 ✨" : "连接中...";
    }

    /** Resolve the notification title for incoming AI messages while preserving legacy fallbacks. */
    static String messageNotificationTitle(
            String senderName,
            String sender,
            String fallbackSender
    ) {
        String configured = senderName == null ? "" : senderName.trim();
        if (!configured.isEmpty()) {
            return "💬 " + configured;
        }
        String raw = sender == null ? "" : sender.trim();
        if (raw.isEmpty()) {
            raw = fallbackSender == null ? "" : fallbackSender.trim();
        }
        if (raw.isEmpty()) {
            return "💬 AI";
        }
        return "💬 " + raw.substring(0, 1).toUpperCase() + raw.substring(1);
    }

    static String messageNotificationPreview(String content) {
        String text = content == null ? "" : content;
        return text.length() > 100 ? text.substring(0, 100) + "..." : text;
    }

    private static boolean hasText(String value) {
        return value != null && !value.trim().isEmpty();
    }
}
