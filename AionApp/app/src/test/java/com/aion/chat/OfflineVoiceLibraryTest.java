package com.aion.chat;

import android.content.SharedPreferences;
import org.junit.Test;
import java.lang.reflect.Proxy;
import java.util.Arrays;
import java.util.Collections;
import java.util.HashSet;
import java.util.List;
import java.util.Set;
import java.util.concurrent.atomic.AtomicReference;
import static org.junit.Assert.*;

public class OfflineVoiceLibraryTest {
    @Test public void reopenedLibraryNeedsEverySegmentAndHidesEvictedEntries() {
        SharedPreferences prefs = preferences();
        Set<String> cache = new HashSet<>();
        String first = "/api/tts/audio/msg_a_s0";
        String next = "/api/tts/audio/msg_a_s1";
        List<String> paths = Arrays.asList(first, next);
        OfflineVoiceLibrary library = new OfflineVoiceLibrary(prefs, cache::contains);
        cache.add(first);
        library.remember("msg_a", paths);
        assertTrue(library.available().isEmpty());

        cache.add(next);
        library.remember("msg_a", paths);
        OfflineVoiceLibrary reopened = new OfflineVoiceLibrary(prefs, cache::contains);
        assertEquals(paths, reopened.playlist("msg_a"));
        reopened.remember("msg_a", Collections.singletonList(first));
        assertEquals(paths, reopened.playlist("msg_a"));
        assertEquals(1, reopened.available().size());
        cache.remove(next);
        assertTrue(reopened.playlist("msg_a").isEmpty());
        assertTrue(reopened.available().isEmpty());
    }

    @Test public void acceptsLocalChatAudioOnlyAndRejectsSegmentHoles() {
        assertTrue(OfflineVoiceLibrary.validPlaylist("", Collections.singletonList("/uploads/123.wav")));
        assertTrue(OfflineVoiceLibrary.validPlaylist("", Collections.singletonList("/cr-uploads/2026-11-20/123.webm")));
        assertTrue(OfflineVoiceLibrary.validPlaylist("msg_a_expressive",
                Collections.singletonList("/api/tts/audio/msg_a_expressive")));
        assertTrue(OfflineVoiceLibrary.isExpressiveVoicePath("/api/tts/audio/msg_a_expressive"));
        assertFalse(OfflineVoiceLibrary.isExpressiveVoicePath("/api/tts/audio/msg_a_s0"));
        assertEquals("主动语音", new OfflineVoiceLibrary.Entry(
                "msg_a_expressive", Collections.singletonList("/api/tts/audio/msg_a_expressive"), 1L).label());
        assertEquals("聊天室主动语音", new OfflineVoiceLibrary.Entry(
                "cm_a_expressive", Collections.singletonList("/api/tts/audio/cm_a_expressive"), 1L).label());
        assertFalse(OfflineVoiceLibrary.validPlaylist("", Collections.singletonList("https://home.test/uploads/123.wav")));
        assertFalse(OfflineVoiceLibrary.validPlaylist("", Collections.singletonList("/uploads/../123.wav")));
        assertFalse(OfflineVoiceLibrary.validPlaylist("msg_a", Arrays.asList(
                "/api/tts/audio/msg_a_s0", "/api/tts/audio/msg_a_s2")));
        assertFalse(OfflineVoiceLibrary.validPlaylist("msg_a", Arrays.asList(
                "/api/tts/audio/msg_a_s0", "/api/tts/audio/msg_b_s1")));
    }

    private static SharedPreferences preferences() {
        AtomicReference<String> value = new AtomicReference<>();
        SharedPreferences.Editor editor = (SharedPreferences.Editor) Proxy.newProxyInstance(
                SharedPreferences.class.getClassLoader(), new Class<?>[]{SharedPreferences.Editor.class}, (self, method, args) -> {
                    if ("putString".equals(method.getName())) value.set((String) args[1]);
                    if ("remove".equals(method.getName())) value.set(null);
                    return "apply".equals(method.getName()) ? null : self;
                });
        return (SharedPreferences) Proxy.newProxyInstance(SharedPreferences.class.getClassLoader(),
                new Class<?>[]{SharedPreferences.class}, (self, method, args) -> {
                    if ("edit".equals(method.getName())) return editor;
                    return value.get() == null ? args[1] : value.get();
                });
    }
}
