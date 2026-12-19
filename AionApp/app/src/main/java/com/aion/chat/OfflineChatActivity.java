package com.aion.chat;

import android.content.Intent;
import android.media.AudioAttributes;
import android.media.MediaPlayer;
import android.media.audiofx.LoudnessEnhancer;
import android.os.Bundle;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import androidx.appcompat.app.AlertDialog;
import androidx.appcompat.app.AppCompatActivity;
import java.io.File;
import java.io.FileInputStream;
import java.util.Collections;
import java.text.DateFormat;
import java.util.Date;
import java.util.List;
import java.util.concurrent.Callable;
import java.util.function.Consumer;

/** 独立的本机只读页面，不启动聊天网页或连接服务器。 */
public final class OfflineChatActivity extends AppCompatActivity {
    private final DateFormat date = DateFormat.getDateTimeInstance(DateFormat.MEDIUM, DateFormat.SHORT);
    private OfflineChatStore store;
    private LinearLayout layout, rows, toolbar;
    private ScrollView scroll;
    private TextView title, status;
    private OfflineChatStore.ThreadRow opened;
    private int generation;
    private final Object speechOwner = new Object();
    private MediaPlayer player;
    private LoudnessEnhancer enhancer;
    private Button playingButton;
    private CharSequence playingLabel;

    @Override protected void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        store = OfflineChatStore.shared(this);
        layout = column();
        layout.setPadding(dp(16), dp(12), dp(16), dp(12));
        title = new TextView(this);
        title.setTextSize(23);
        layout.addView(title);
        toolbar = new LinearLayout(this);
        layout.addView(toolbar);
        status = new TextView(this);
        layout.addView(status);
        scroll = new ScrollView(this);
        rows = column();
        scroll.addView(rows);
        layout.addView(scroll, new LinearLayout.LayoutParams(-1, 0, 1));
        setContentView(layout);
        showThreads();
    }

    private void showThreads() {
        stopAudio();
        opened = null;
        int token = ++generation;
        title.setText(R.string.offline_chat_title);
        status.setText("正在读取这台手机上的记录…");
        toolbar.removeAllViews();
        toolbar.addView(button("返回", this::finish));
        toolbar.addView(button("最近听过", () -> startActivity(new Intent(this, OfflineVoiceActivity.class))));
        toolbar.addView(button("清理副本", () -> new AlertDialog.Builder(this)
                .setTitle("清理这台手机的离线聊天？")
                .setMessage("不会删除服务器上的聊天，也不会清理语音。下次打开在线聊天会重新保存。")
                .setNegativeButton("取消", null)
                .setPositiveButton("清理", (dialog, which) -> load(++generation, () -> {
                    store.clear(); return true;
                }, result -> showThreads())).show()));
        rows.removeAllViews();
        load(token, store::threads, threads -> {
            status.setText(threads.isEmpty() ? "还没有保存的聊天。请先联网打开一个会话。"
                    : "只显示这台手机上已保存的消息，不含未加载的历史。");
            for (OfflineChatStore.ThreadRow row : threads) {
                String kind = row.id.startsWith("room:") ? "聊天室" : "私聊";
                rows.addView(button(kind + " · " + row.title, () -> showThread(row)));
            }
            scroll.scrollTo(0, 0);
        });
    }

    private void showThread(OfflineChatStore.ThreadRow row) {
        stopAudio();
        opened = row;
        ++generation;
        title.setText(row.title);
        status.setText("离线只读");
        toolbar.removeAllViews();
        toolbar.addView(button("会话列表", this::showThreads));
        rows.removeAllViews();
        loadMessages(null);
    }

    private void loadMessages(OfflineChatStore.Message before) {
        OfflineChatStore.ThreadRow chat = opened;
        if (chat == null) return;
        Button older = before == null ? null : (Button) rows.getChildAt(0);
        if (older != null) older.setEnabled(false);
        load(generation, () -> {
            List<OfflineChatStore.Message> page = store.page(chat.id, before);
            List<String> lookupIds = new java.util.ArrayList<>(page.size() * 2);
            for (OfflineChatStore.Message message : page) {
                lookupIds.add(message.id);
                lookupIds.add(message.id + "_expressive");
            }
            java.util.Map<String, List<String>> speech = OfflineVoiceLibrary.shared(this).playlists(lookupIds);
            return new ChatPage(page, speech);
        }, page -> {
            if (older != null) rows.removeView(older);
            addPage(page, before == null);
        });
    }

    private static final class ChatPage {
        final List<OfflineChatStore.Message> messages;
        final java.util.Map<String, List<String>> speech;
        ChatPage(List<OfflineChatStore.Message> messages, java.util.Map<String, List<String>> speech) {
            this.messages = messages; this.speech = speech;
        }
    }

    private void addPage(ChatPage page, boolean first) {
        List<OfflineChatStore.Message> messages = page.messages;
        int previousHeight = rows.getHeight();
        int previousY = scroll.getScrollY();
        for (OfflineChatStore.Message message : messages) {
            LinearLayout row = column();
            TextView body = new TextView(this);
            body.setText(message.sender + " · " + date.format(new Date((long) (message.sent * 1000)))
                    + "\n" + message.body);
            body.setTextSize(16);
            body.setTextIsSelectable(true);
            body.setPadding(dp(8), dp(12), dp(8), dp(12));
            row.addView(body);
            for (String path : message.voices) {
                addAudioButton(row, "播放语音", Collections.singletonList(path));
            }
            List<String> expressive = page.speech.get(message.id + "_expressive");
            if (expressive != null && !expressive.isEmpty() && !message.voices.contains(expressive.get(0))) {
                addAudioButton(row, "播放语音", expressive);
            }
            List<String> speech = page.speech.get(message.id);
            if (speech != null) addAudioButton(row, "重听朗读", speech);
            rows.addView(row, 0);
        }
        if (messages.size() == 50) {
            OfflineChatStore.Message earliest = messages.get(messages.size() - 1);
            rows.addView(button("加载更早的本机消息", () -> loadMessages(earliest)), 0);
        } else {
            status.setText(first && messages.isEmpty() ? "这个会话没有保存的文字消息。" : "已到本机保存的最早一条");
        }
        int token = generation;
        scroll.post(() -> {
            if (token != generation) return;
            if (first) scroll.fullScroll(ScrollView.FOCUS_DOWN);
            else scroll.scrollTo(0, Math.max(0, previousY + rows.getHeight() - previousHeight));
        });
    }

    private void addAudioButton(LinearLayout row, String label, List<String> paths) {
        Button button = new Button(this);
        button.setText(label);
        button.setOnClickListener(v -> {
            boolean stopping = playingButton == button;
            stopAudio();
            if (stopping) return;
            playingButton = button;
            playingLabel = label;
            button.setText("停止播放");
            TtsPlaybackCoordinator.shared.request(speechOwner, () -> playSegment(button, paths, 0));
        });
        row.addView(button);
    }

    private void playSegment(Button button, List<String> paths, int index) {
        if (playingButton != button) return;
        if (index >= paths.size()) { stopAudio(); return; }
        File file = MediaCacheStore.shared(this).cachedAudio(paths.get(index), true);
        if (file == null) { audioFailed(); return; }
        MediaPlayer current = new MediaPlayer();
        player = current;
        try (FileInputStream input = new FileInputStream(file)) {
            current.setAudioAttributes(new AudioAttributes.Builder().setUsage(AudioAttributes.USAGE_MEDIA)
                    .setContentType(AudioAttributes.CONTENT_TYPE_SPEECH).build());
            current.setDataSource(input.getFD());
            current.setOnPreparedListener(ready -> {
                if (player != ready) return;
                try {
                    enhancer = PlaybackLoudness.attach(this, ready);
                    ready.start();
                } catch (RuntimeException error) { audioFailed(); }
            });
            current.setOnCompletionListener(done -> {
                if (player != done) return;
                releasePlayer();
                playSegment(button, paths, index + 1);
            });
            current.setOnErrorListener((failed, what, extra) -> {
                if (player == failed) audioFailed();
                return true;
            });
            current.prepareAsync();
        } catch (Exception error) { audioFailed(); }
    }

    private void audioFailed() {
        stopAudio();
        android.widget.Toast.makeText(this, "这条语音不在本机缓存中或无法播放，联网后可以重听。",
                android.widget.Toast.LENGTH_SHORT).show();
    }

    private void releasePlayer() {
        if (enhancer != null) { enhancer.release(); enhancer = null; }
        if (player != null) { player.release(); player = null; }
    }

    private void stopAudio() {
        releasePlayer();
        TtsPlaybackCoordinator.shared.release(speechOwner);
        if (playingButton != null) playingButton.setText(playingLabel);
        playingButton = null;
    }

    private <T> void load(int token, Callable<T> work, Consumer<T> show) {
        OfflineChatStore.IO.execute(() -> {
            try {
                T result = work.call();
                runOnUiThread(() -> { if (token == generation && !isFinishing()) show.accept(result); });
            } catch (Exception error) {
                runOnUiThread(() -> {
                    if (token == generation && !isFinishing()) status.setText("读取本机聊天失败，请返回后再试。");
                });
            }
        });
    }
    private LinearLayout column() {
        LinearLayout result = new LinearLayout(this);
        result.setOrientation(LinearLayout.VERTICAL);
        return result;
    }
    private Button button(String label, Runnable click) {
        Button result = new Button(this);
        result.setText(label);
        result.setOnClickListener(v -> click.run());
        return result;
    }
    private int dp(int value) { return Math.round(value * getResources().getDisplayMetrics().density); }
    @Override public void onBackPressed() { if (opened == null) super.onBackPressed(); else showThreads(); }
    @Override protected void onStop() { stopAudio(); super.onStop(); }
    @Override protected void onDestroy() { ++generation; super.onDestroy(); }
}
