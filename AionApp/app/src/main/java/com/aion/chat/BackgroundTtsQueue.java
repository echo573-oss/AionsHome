package com.aion.chat;

import java.util.LinkedHashMap;
import java.util.LinkedHashSet;
import java.util.TreeMap;
import java.util.ArrayList;
import java.util.List;
import java.util.function.BiConsumer;

/** Main-thread queue for the same segmented speech protocol used by the chat pages. */
final class BackgroundTtsQueue {
    private static final class Message {
        final TreeMap<Integer, String> chunks = new TreeMap<>();
        final List<String> heard = new ArrayList<>();
        int next;
        boolean finished;
        boolean receivedDone;
        boolean incomplete;
    }
    private final LinkedHashMap<String, Message> messages = new LinkedHashMap<>();
    private final LinkedHashSet<String> completed = new LinkedHashSet<>();
    private final BiConsumer<String, List<String>> onFullyPlayed;

    BackgroundTtsQueue() { this((id, urls) -> {}); }

    BackgroundTtsQueue(BiConsumer<String, List<String>> onFullyPlayed) {
        this.onFullyPlayed = onFullyPlayed;
    }

    void offer(String id, int seq, String url) {
        if (id.isEmpty() || seq < 0 || url.isEmpty() || completed.contains(id)) return;
        Message message = messages.get(id);
        if (message == null) {
            message = new Message();
            messages.put(id, message);
        }
        if (seq >= message.next) message.chunks.putIfAbsent(seq, url);
    }

    void finish(String id) {
        Message message = messages.get(id);
        if (message != null) message.finished = message.receivedDone = true;
    }

    void finishPending() {
        for (Message message : messages.values()) message.finished = true;
        next();
    }

    boolean contains(String id) { return messages.containsKey(id); }

    java.util.List<String> upcoming(int limit) {
        java.util.List<String> urls = new java.util.ArrayList<>();
        for (Message message : messages.values()) {
            for (String url : message.chunks.tailMap(message.next).values()) {
                if (urls.size() >= limit) return urls;
                urls.add(url);
            }
        }
        return urls;
    }

    boolean cancel(String id) {
        boolean wasFirst = !messages.isEmpty() && messages.keySet().iterator().next().equals(id);
        messages.remove(id);
        remember(id);
        return wasFirst;
    }

    String next() {
        while (!messages.isEmpty()) {
            String id = messages.keySet().iterator().next();
            Message message = messages.get(id);
            String url = message.chunks.get(message.next);
            if (url != null || !message.finished) return url;
            Integer remaining = message.chunks.ceilingKey(message.next);
            if (remaining != null) {
                message.next = remaining;
                return message.chunks.get(remaining);
            }
            messages.remove(id);
            remember(id);
            if (message.receivedDone && !message.incomplete && !message.heard.isEmpty()) {
                onFullyPlayed.accept(id, message.heard);
            }
        }
        return null;
    }

    void advance() { advance(true); }

    void advance(boolean heard) {
        if (messages.isEmpty()) return;
        Message message = messages.values().iterator().next();
        String url = message.chunks.remove(message.next++);
        if (!heard || url == null || message.next != message.heard.size() + 1 || message.heard.size() >= 256) {
            message.incomplete = true;
        }
        if (!message.incomplete) message.heard.add(url);
        next();
    }

    boolean hasPending() {
        next();
        return !messages.isEmpty();
    }

    String currentMessageId() {
        next();
        return messages.isEmpty() ? null : messages.keySet().iterator().next();
    }

    void clear() {
        for (String id : messages.keySet()) remember(id);
        messages.clear();
    }

    private void remember(String id) {
        completed.add(id);
        while (completed.size() > 64) completed.remove(completed.iterator().next());
    }
}
