package com.aion.chat;

import java.nio.charset.StandardCharsets;
import java.nio.file.Files;
import java.nio.file.Paths;
import org.junit.Test;

import static org.junit.Assert.assertTrue;

public class SupervisionPackagingGuardTest {
    @Test
    public void manifestKeepsRecoveryAndOverlayPermissions() throws Exception {
        String xml = new String(Files.readAllBytes(
                Paths.get("src/main/AndroidManifest.xml")), StandardCharsets.UTF_8);
        assertTrue(xml.contains("android.permission.WRITE_SECURE_SETTINGS"));
        assertTrue(xml.contains("android.permission.SYSTEM_ALERT_WINDOW"));
        assertTrue(xml.contains("android.intent.category.LAUNCHER"));
    }
}
