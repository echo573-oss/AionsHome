package com.aion.chat;

import org.junit.Test;
import static org.junit.Assert.*;

public class BackgroundTtsQueueTest {
    @Test public void indexesOnlyCompleteSuccessfullyPlayedMessages() {
        java.util.List<String> saved = new java.util.ArrayList<>();
        BackgroundTtsQueue queue = new BackgroundTtsQueue((id, urls) -> saved.add(id + ":" + urls));
        queue.offer("ok", 0, "/zero");
        queue.offer("ok", 1, "/one");
        queue.advance(true);
        queue.advance(true);
        assertTrue(saved.isEmpty());
        queue.finish("ok");
        assertNull(queue.next());
        assertEquals(java.util.Collections.singletonList("ok:[/zero, /one]"), saved);

        queue.offer("failed", 0, "/zero");
        queue.finish("failed");
        queue.advance(false);
        queue.offer("hole", 1, "/one");
        queue.finish("hole");
        assertEquals("/one", queue.next());
        queue.advance(true);
        queue.offer("disconnected", 0, "/zero");
        queue.advance(true);
        queue.finishPending();
        assertEquals(1, saved.size());
    }
    @Test public void cancelOneReplyKeepsOtherSpeakerAndRejectsLateChunks() {
        BackgroundTtsQueue queue = new BackgroundTtsQueue();
        queue.offer("good", 0, "/good");
        queue.offer("bad", 0, "/bad");
        assertFalse(queue.cancel("bad"));
        assertEquals("/good", queue.next());
        queue.offer("bad", 0, "/late");
        assertFalse(queue.contains("bad"));
        assertTrue(queue.cancel("good"));
        assertNull(queue.next());
    }

    @Test public void ordersSegmentsAndMessagesAndIgnoresDuplicates() {
        BackgroundTtsQueue queue = new BackgroundTtsQueue();
        queue.offer("checkpoint", 1, "/one");
        queue.offer("sentinel", 0, "/next");
        assertNull(queue.next());
        queue.offer("checkpoint", 0, "/zero");
        assertEquals("/zero", queue.next());
        queue.offer("checkpoint", 0, "/duplicate");
        queue.advance();
        assertEquals("/one", queue.next());
        queue.finish("checkpoint");
        queue.advance();
        assertEquals("/next", queue.next());
        queue.finish("sentinel");
        queue.advance();
        assertFalse(queue.hasPending());
        queue.offer("checkpoint", 0, "/late-copy");
        assertNull(queue.next());
    }

    @Test public void handoffSkipsSegmentsAlreadyPlayedByTheWebView() {
        BackgroundTtsQueue queue = new BackgroundTtsQueue();
        queue.offer("monitor", 2, "/remaining");
        assertNull(queue.next());
        queue.finish("monitor");
        assertEquals("/remaining", queue.next());
        queue.advance();
        assertNull(queue.next());
    }

    @Test public void clearStopsQueuedSpeech() {
        BackgroundTtsQueue queue = new BackgroundTtsQueue();
        queue.offer("monitor", 0, "/speech");
        queue.clear();
        assertFalse(queue.hasPending());
        assertNull(queue.next());
    }

    @Test public void lostConnectionDoesNotLeaveNextMessageWaitingForMissingDone() {
        BackgroundTtsQueue queue = new BackgroundTtsQueue();
        queue.offer("interrupted", 0, "/first");
        queue.advance();
        queue.finishPending();
        queue.offer("new-monitor", 0, "/next");
        assertEquals("/next", queue.next());
    }
}
