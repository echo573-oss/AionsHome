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
        super(context, new File(context.getNoBackupFilesDir(), "offline-chat.db").getPath(), null, 1);
    }

    @Override public void onCreate(SQLiteDatabase db) {
        db.execSQL("CREATE TABLE threads (id TEXT PRIMARY KEY, title TEXT NOT NULL, saved INTEGER NOT NULL)");
        db.execSQL("CREATE TABLE messages (chat TEXT NOT NULL, id TEXT NOT NULL, sender TEXT NOT NULL,"
                + " body TEXT NOT NULL, voices TEXT NOT NULL, sent REAL NOT NULL, PRIMARY KEY(chat,id))");
        db.execSQL("CREATE INDEX messages_order ON messages(chat,sent,id)");
    }
    @Override public void onUpgrade(SQLiteDatabase db, int oldVersion, int newVersion) {}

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
                db.insertWithOnConflict("threads", null, thread, SQLiteDatabase.CONFLICT_REPLACE);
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
        List<Message> rows = new ArrayList<>();
        String where = before == null ? "" : " AND (sent < ? OR (sent = ? AND id < ?))";
        String[] args = before == null ? new String[]{chat}
                : new String[]{chat, String.valueOf(before.sent), String.valueOf(before.sent), before.id};
        try (Cursor c = getReadableDatabase().rawQuery("SELECT id,sender,body,sent,voices FROM messages WHERE chat=?"
                + where + " ORDER BY sent DESC,id DESC LIMIT 50", args)) {
            while (c.moveToNext()) {
                List<String> voices;
                try { voices = voicePaths(new JSONArray(c.getString(4))); }
                catch (Exception ignored) { voices = new ArrayList<>(); }
                rows.add(new Message(c.getString(0), c.getString(1), c.getString(2), c.getDouble(3), voices));
            }
        }
        return rows;
    }
    private static List<String> voicePaths(JSONArray items) {
        List<String> paths = new ArrayList<>();
        if (items == null) return paths;
        for (int i = 0; i < Math.min(items.length(), 6); i++) {
            String path = items.optString(i);
            if (OfflineVoiceLibrary.isVoiceUpload(path)) paths.add(path);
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
