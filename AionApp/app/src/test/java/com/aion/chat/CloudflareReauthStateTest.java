package com.aion.chat;

import org.junit.Test;

import static org.junit.Assert.assertFalse;
import static org.junit.Assert.assertTrue;

public class CloudflareReauthStateTest {
    @Test
    public void bypassesExactlyOneProtectedMainDocumentPerAuthenticationAttempt() {
        CloudflareReauthState state = new CloudflareReauthState();
        String configured = "https://family.example.net/chat";

        assertFalse(state.begin("http://100.64.0.1:8080/chat", configured));
        assertFalse(state.begin("https://other.example.net/chat", configured));
        assertTrue(state.begin(configured, configured));
        assertFalse(state.begin(configured, configured));

        assertFalse(state.shouldBypass(
                configured, "https://family.example.net/static/chatroom.css", false, configured));
        assertTrue(state.shouldBypass(configured, configured, true, configured));
        assertFalse(state.shouldBypass(configured, configured, true, configured));

        state.reset();
        assertTrue(state.begin(configured, configured));
    }
}
