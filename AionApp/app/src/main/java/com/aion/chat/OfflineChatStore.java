package com.aion.chat;

import android.content.ContentValues;
import android.content.Context;
import android.database.Cursor;
import android.database.sqlite.SQLiteDatabase;
import android.database.sqlite.SQLiteOpenHelper;
import org.json.JSONArray;
import org.json.JSONObject;
import java.io.File;
import java.util.ArrayList;
import java.util.List;

/** 手机专用的只读聊天副本；不写服务器，也不进入 Android 云备份。 */
final class OfflineChatStore extends SQLiteOpenHelper {
    static final String ACTION = "com.aion.chat.OPEN_OFFLINE_CHAT";
    static final java.util.concurrent.Executor IO = java.util.concurrent.Executors.newSingleThreadExecutor();
    private static final int PER_CHAT = 500;
    private static final int CHAT_LIMIT = 30;
    private static OfflineChatStore shared;

    static synchronized OfflineChatStore shared(Context context) {
        if (shared == null) shared = new OfflineChatStore(context.getApplicationContext());
        return shared;
    }

    private OfflineChatStore(Context context) {
        super(context, new File(context.getNoBackupFilesDir(), "offline-chat.db").getPath(), null, 2);
    }

    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT NOT NULL, saved INTEGER NOT NULL,"
                + " room_type TEXT NOT NULL DEFAULT '')");
        db.execSQL("CREATE TABLE messages (chat TEXT NOT NULL, id TEXT NOT NULL, sender TEXT NOT NULL,"
                + " body TEXT NOT NULL, voices TEXT NOT NULL, sent REAL NOT NULL, PRIMARY KEY(chat,id))");
        db.execSQL("CREATE INDEX messages_order ON messages(chat,sent,id)");
    }
    @Override public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {
        if (oldVersion < 2) db.execSQL("ALTER TABLE threads ADD COLUMN room_type TEXT NOT NULL DEFAULT ''");
    }

    static boolean validScope(String key) {
        return key.matches("(private|room):[A-Za-z0-9_-]{1,160}");
    }

    void apply(String payload) throws Exception {
        if (payload == null || payload.length() > 1_600_000) return;
        JSONObject page = new JSONObject(payload);
        String chat = page.optString("scope");
        if (!validScope(chat)) return;
        String mode = page.optString("mode");
        JSONArray rows = page.optJSONArray("messages");
        SQLiteDatabase db = getWritableDatabase();
        db.beginTransaction();
        try {
            if ("removeChat".equals(mode)) {
                db.delete("messages", "chat=?", new String[]{chat});
                db.delete("threads", "id=?", new String[]{chat});
            } else if ("removeMessage".equals(mode)) {
                db.delete("messages", "chat=? AND id=?", new String[]{chat, page.optString("id")});
            } else if (rows != null && rows.length() <= 100 &&
                    ("head".equals(mode) || "older".equals(mode) || "live".equals(mode))) {
                if ("head".equals(mode)) {
                    double min = Double.POSITIVE_INFINITY;
                    for (int i = 0; i < rows.length(); i++) {
                        JSONObject row = rows.optJSONObject(i);
                        if (row != null) min = Math.min(min, row.optDouble("time", Double.POSITIVE_INFINITY));
                    }
                    // 满页时只替换确认覆盖的尾部，保留同一秒可能还没翻到的旧消息。
                    if (page.optBoolean("all")) db.delete("messages", "chat=?", new String[]{chat});
                    else if (Double.isFinite(min))
                        db.delete("messages", "chat=? AND sent>?", new String[]{chat, Double.toString(min)});
                }
                ContentValues thread = new ContentValues();
                thread.put("id", chat);
                thread.put("title", trim(page.optString("title", "聊天"), 120));
                thread.put("saved", System.currentTimeMillis());
                String roomType = page.optString("roomType");
                if ("group".equals(roomType) || "connor_1v1".equals(roomType)) thread.put("room_type", roomType);
                if (db.update("threads", thread, "id=?", new String[]{chat}) == 0) db.insertOrThrow("threads", null, thread);
                for (int i = 0; i < rows.length(); i++) {
                    JSONObject row = rows.optJSONObject(i);
                    if (row == null) continue;
                    String id = row.optString("id");
                    double time = row.optDouble("time");
                    if (id.isEmpty() || id.length() > 160 || id.startsWith("temp_") || !Double.isFinite(time)) continue;
                    ContentValues message = new ContentValues();
                    message.put("chat", chat);
                    message.put("id", id);
                    message.put("sender", trim(row.optString("sender"), 40));
                    message.put("body", trim(row.optString("text"), 16000));
                    message.put("voices", new JSONArray(voicePaths(row.optJSONArray("voices"))).toString());
                    message.put("sent", time);
                    db.insertWithOnConflict("messages", null, message, SQLiteDatabase.CONFLICT_REPLACE);
                }
                db.execSQL("DELETE FROM messages WHERE chat=? AND rowid NOT IN "
                        + "(SELECT rowid FROM messages WHERE chat=? ORDER BY sent DESC,id DESC LIMIT " + PER_CHAT + ")",
                        new String[]{chat, chat});
                db.execSQL("DELETE FROM threads WHERE id NOT IN "
                        + "(SELECT id FROM threads ORDER BY saved DESC,id LIMIT " + CHAT_LIMIT + ")");
                db.execSQL("DELETE FROM messages WHERE chat NOT IN (SELECT id FROM threads)");
            }
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }

    static final class ThreadRow {
        final String id, title;
        ThreadRow(String id, String title) { this.id = id; this.title = title; }
    }
    static final class Message {
        final String id, sender, body;
        final List<String> voices;
        final double sent;
        Message(String id, String sender, String body, double sent, List<String> voices) {
            this.id = id; this.sender = sender; this.body = body; this.sent = sent; this.voices = voices;
        }
    }
    List<ThreadRow> threads() {
        List<ThreadRow> rows = new ArrayList<>();
        try (Cursor c = getReadableDatabase().rawQuery("SELECT id,title FROM threads ORDER BY saved DESC,id", null)) {
            while (c.moveToNext()) rows.add(new ThreadRow(c.getString(0), c.getString(1)));
        }
        return rows;
    }
    List<Message> page(String chat, Message before) {
        return page(chat, before == null ? null : before.sent, before == null ? "" : before.id, 50, false);
    }

    private List<Message> page(String chat, Double cursor, String cursorId, int limit, boolean newer) {
        List<Message> rows = new ArrayList<>();
        String op = newer ? ">" : "<";
        String order = newer ? " ASC" : " DESC";
        boolean hasId = cursor != null && !cursorId.isEmpty();
        String where = cursor == null ? "" : hasId
                ? " AND (sent " + op + " ? OR (sent = ? AND id " + op + " ?))" : " AND sent " + op + " ?";
        String[] args = cursor == null ? new String[]{chat} : hasId
                ? new String[]{chat, cursor.toString(), cursor.toString(), cursorId} : new String[]{chat, cursor.toString()};
        try (Cursor c = getReadableDatabase().rawQuery("SELECT id,sender,body,sent,voices FROM messages WHERE chat=?"
                + where + " ORDER BY sent" + order + ",id" + order + " LIMIT " + limit, args)) {
            while (c.moveToNext()) {
                List<String> voices;
                try { voices = voicePaths(new JSONArray(c.getString(4))); }
                catch (Exception ignored) { voices = new ArrayList<>(); }
                rows.add(new Message(c.getString(0), c.getString(1), c.getString(2), c.getDouble(3), voices));
            }
        }
        return rows;
    }

    JSONArray read(JSONObject request) throws Exception {
        JSONArray result = new JSONArray();
        String kind = request.optString("kind");
        if (!"private".equals(kind) && !"room".equals(kind)) return result;
        String scope = request.optString("scope");
        if (scope.isEmpty()) {
            try (Cursor c = getReadableDatabase().rawQuery(
                    "SELECT id,title,room_type,(SELECT COUNT(*) FROM messages WHERE chat=threads.id)"
                            + " FROM threads WHERE id LIKE ? ORDER BY saved DESC,id", new String[]{kind + ":%"})) {
                while (c.moveToNext()) {
                    String id = c.getString(0).substring(kind.length() + 1);
                    JSONObject thread = new JSONObject().put("id", id).put("title", c.getString(1))
                            .put("message_count", c.getInt(3));
                    if ("room".equals(kind)) {
                        String type = c.getString(2);
                        thread.put("type", type.isEmpty() ? ("connor_unified".equals(id) ? "connor_1v1" : "group") : type);
                    }
                    result.put(thread);
                }
            }
            return result;
        }
        if (!validScope(scope) || !scope.startsWith(kind + ":")) return result;
        String owner = scope.substring(kind.length() + 1);
        double before = request.optDouble("before");
        double after = request.optDouble("after");
        boolean newer = request.has("after");
        if (newer && (!Double.isFinite(after) || Double.isFinite(before))) return result;
        int limit = Math.max(1, Math.min(100, request.optInt("limit", 50)));
        List<Message> messages = page(scope, newer ? Double.valueOf(after) : Double.isFinite(before) ? Double.valueOf(before) : null,
                request.optString(newer ? "afterId" : "beforeId"), limit, newer);
        if (!newer) java.util.Collections.reverse(messages);
        boolean room = "room".equals(kind);
        for (Message message : messages) {
            if (!message.id.matches("[A-Za-z0-9_-]{1,160}")) continue;
            String sender = "我".equals(message.sender) ? "user" : "系统".equals(message.sender) ? "system"
                    : "Connor".equals(message.sender) && room ? "connor" : room ? "aion" : "assistant";
            JSONArray attachments = new JSONArray();
            for (String path : message.voices) {
                if (OfflineVoiceLibrary.isExpressiveVoicePath(path)) {
                    attachments.put(new JSONObject().put("type", "expressive_voice")
                            .put("status", "ready").put("url", path).put("msg_id", message.id));
                } else {
                    attachments.put(new JSONObject().put("type", "voice").put("url", path));
                }
            }
            result.put(new JSONObject().put("id", message.id).put(room ? "room_id" : "conv_id", owner)
                    .put(room ? "sender" : "role", sender).put("content", message.body)
                    .put("created_at", message.sent).put("attachments", attachments));
        }
        return result;
    }
    private static List<String> voicePaths(JSONArray items) {
        List<String> paths = new ArrayList<>();
        if (items == null) return paths;
        for (int i = 0; i < Math.min(items.length(), 6); i++) {
            String path = items.optString(i);
            if (OfflineVoiceLibrary.isVoiceUpload(path) || OfflineVoiceLibrary.isExpressiveVoicePath(path)) {
                paths.add(path);
            }
        }
        return paths;
    }
    void clear() {
        SQLiteDatabase db = getWritableDatabase();
        db.beginTransaction();
        try {
            db.delete("messages", null, null);
            db.delete("threads", null, null);
            db.setTransactionSuccessful();
        } finally { db.endTransaction(); }
    }
    private static String trim(String value, int limit) {
        if (value.length() <= limit) return value;
        int end = Character.isHighSurrogate(value.charAt(limit - 1)) ? limit - 1 : limit;
        return value.substring(0, end) + "…（离线副本截断）";
    }
}
