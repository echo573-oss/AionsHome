package com.aion.chat;

import android.content.Context;
import android.content.SharedPreferences;
import org.json.JSONArray;
import org.json.JSONObject;
import java.util.ArrayList;
import java.util.Collections;
import java.util.List;
import java.util.function.Predicate;
import java.util.regex.Pattern;

/** 只保存播放清单和时间，不保存聊天正文，也不额外复制音频。 */
final class OfflineVoiceLibrary {
    static final String SHORTCUT_ACTION = "com.aion.chat.OPEN_OFFLINE_VOICE";
    static final String TTS = "/api/tts/audio/";
    private static final Pattern UPLOAD = Pattern.compile(
            "/(?:uploads/|cr-uploads/(?:[0-9]{4}-[0-9]{2}-[0-9]{2}/)?)[A-Za-z0-9_-]{1,100}\\.[a-zA-Z0-9]{2,8}");
    private static final Pattern ID = Pattern.compile("[A-Za-z0-9_-]{1,160}");
    private static final String KEY = "recent";
    private static final int LIMIT = 100;
    private static final int MAX_SEGMENTS = 256;
    private final SharedPreferences prefs;
    private final Predicate<String> exists;
    private static OfflineVoiceLibrary shared;

    static synchronized OfflineVoiceLibrary shared(Context context) {
        if (shared == null) {
            MediaCacheStore cache = MediaCacheStore.shared(context);
            shared = new OfflineVoiceLibrary(
                    context.getSharedPreferences("offline_voice_v1", Context.MODE_PRIVATE),
                    path -> cache.cachedAudio(path, false) != null);
        }
        return shared;
    }

    OfflineVoiceLibrary(SharedPreferences prefs, Predicate<String> exists) {
        this.prefs = prefs;
        this.exists = exists;
    }

    static boolean isVoiceUpload(String path) {
        return path != null && UPLOAD.matcher(path).matches();
    }

    static boolean isExpressiveVoicePath(String path) {
        if (path == null || !path.startsWith(TTS)) return false;
        String id = path.substring(TTS.length());
        return id.endsWith("_expressive") && ID.matcher(id).matches();
    }

    static boolean isLocalAudioPath(String path) {
        return isVoiceUpload(path) || (path != null && path.startsWith(TTS)
                && ID.matcher(path.substring(TTS.length())).matches());
    }

    static boolean validPlaylist(String id, List<String> paths) {
        if (paths.isEmpty() || paths.size() > MAX_SEGMENTS) return false;
        if ("".equals(id)) return paths.size() == 1 && isVoiceUpload(paths.get(0));
        if (id == null || !ID.matcher(id).matches()) return false;
        boolean expressive = id.endsWith("_expressive") && paths.size() == 1 && (TTS + id).equals(paths.get(0));
        if (expressive) return true;
        for (int i = 0; i < paths.size(); i++) {
            if (!(TTS + id + "_s" + i).equals(paths.get(i))) return false;
        }
        return true;
    }

    static final class Entry {
        final String id;
        final List<String> paths;
        final long playedAt;

        Entry(String id, List<String> paths, long playedAt) {
            this.id = id;
            this.paths = Collections.unmodifiableList(new ArrayList<>(paths));
            this.playedAt = playedAt;
        }

        String label() {
            if (id.isEmpty()) return paths.get(0).startsWith("/cr-uploads/") ? "聊天室语音消息" : "私聊语音消息";
            if (id.endsWith("_expressive")) return id.startsWith("cm_") ? "聊天室主动语音" : "主动语音";
            return id.startsWith("cm_") ? "聊天室朗读" : "朗读";
        }
    }

    synchronized void remember(String id, List<String> paths) {
        if (!validPlaylist(id, paths) || !paths.stream().allMatch(exists)) return;
        List<Entry> entries = read();
        // 不拿短清单覆盖已确认的长清单。
        for (Entry old : entries) {
            if (!id.isEmpty() && id.equals(old.id) && old.paths.size() > paths.size()) return;
        }
        entries.removeIf(entry -> entry.paths.get(0).equals(paths.get(0)));
        entries.add(0, new Entry(id, paths, System.currentTimeMillis()));
        write(entries.subList(0, Math.min(entries.size(), LIMIT)));
    }

    synchronized List<String> playlist(String id) {
        if (id == null || id.isEmpty()) return Collections.emptyList();
        for (Entry entry : read()) {
            if (id.equals(entry.id) && entry.paths.stream().allMatch(exists)) return entry.paths;
        }
        return Collections.emptyList();
    }

    synchronized java.util.Map<String, List<String>> playlists(List<String> ids) {
        java.util.Set<String> wanted = new java.util.HashSet<>(ids);
        java.util.Map<String, List<String>> found = new java.util.HashMap<>();
        for (Entry entry : read()) {
            if (wanted.contains(entry.id) && entry.paths.stream().allMatch(exists)) found.put(entry.id, entry.paths);
        }
        return found;
    }

    synchronized List<Entry> available() {
        List<Entry> entries = read();
        if (entries.removeIf(entry -> !entry.paths.stream().allMatch(exists))) write(entries);
        return entries;
    }

    synchronized void clear() {
        prefs.edit().remove(KEY).apply();
    }

    private List<Entry> read() {
        List<Entry> entries = new ArrayList<>();
        try {
            JSONArray json = new JSONArray(prefs.getString(KEY, "[]"));
            for (int i = 0; i < Math.min(json.length(), LIMIT); i++) {
                JSONObject item = json.optJSONObject(i);
                if (item == null) continue;
                String id = item.optString("id");
                JSONArray urls = item.optJSONArray("paths");
                List<String> paths = parsePaths(urls);
                if (validPlaylist(id, paths)) entries.add(new Entry(id, paths, item.optLong("at")));
            }
        } catch (Exception ignored) {}
        return entries;
    }

    static List<String> parsePaths(JSONArray urls) {
        if (urls == null || urls.length() > MAX_SEGMENTS) return Collections.emptyList();
        List<String> paths = new ArrayList<>();
        for (int j = 0; j < urls.length(); j++) paths.add(urls.optString(j));
        return paths;
    }

    private void write(List<Entry> entries) {
        JSONArray json = new JSONArray();
        for (Entry entry : entries) {
            try {
                json.put(new JSONObject().put("id", entry.id)
                        .put("paths", new JSONArray(entry.paths)).put("at", entry.playedAt));
            } catch (Exception ignored) {}
        }
        prefs.edit().putString(KEY, json.toString()).apply();
    }
}
