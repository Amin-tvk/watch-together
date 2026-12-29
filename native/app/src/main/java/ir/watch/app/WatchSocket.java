package ir.watch.app;

import android.util.Base64;

import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Socket;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;

import javax.net.ssl.HttpsURLConnection;
import javax.net.ssl.SSLSocket;
import javax.net.ssl.SSLSocketFactory;

final class WatchSocket {
    interface Listener {
        void onMessage(JSONObject message);
        void onClosed();
    }

    private final WatchApp app;
    private final Listener listener;
    private Socket socket;
    private OutputStream output;
    private volatile boolean open;
    private final SecureRandom random = new SecureRandom();

    WatchSocket(WatchApp app, Listener listener) {
        this.app = app;
        this.listener = listener;
    }

    void connect() {
        Thread thread = new Thread(this::run, "watch-socket");
        thread.start();
    }

    synchronized void send(JSONObject payload) {
        if (!open || output == null) return;
        try {
            writeFrame(payload.toString().getBytes(StandardCharsets.UTF_8));
        } catch (Exception ignored) {
            close();
        }
    }

    synchronized void close() {
        open = false;
        try {
            if (socket != null) socket.close();
        } catch (Exception ignored) {
        }
        socket = null;
        output = null;
    }

    private void run() {
        try {
            SSLSocketFactory factory = HttpsURLConnection.getDefaultSSLSocketFactory();
            java.net.URL base = new java.net.URL(WatchApp.BASE);
            int port = base.getPort() > 0 ? base.getPort() : 443;
            SSLSocket ssl = (SSLSocket) factory.createSocket(base.getHost(), port);
            ssl.startHandshake();
            socket = ssl;
            output = ssl.getOutputStream();
            InputStream input = ssl.getInputStream();
            byte[] nonce = new byte[16];
            random.nextBytes(nonce);
            String key = Base64.encodeToString(nonce, Base64.NO_WRAP);
            String request = "GET /ws HTTP/1.1\r\n"
                + "Host: " + base.getHost() + (base.getPort() > 0 ? ":" + base.getPort() : "") + "\r\n"
                + "Upgrade: websocket\r\n"
                + "Connection: Upgrade\r\n"
                + "Sec-WebSocket-Key: " + key + "\r\n"
                + "Sec-WebSocket-Version: 13\r\n"
                + "Authorization: " + app.authHeader() + "\r\n"
                + "\r\n";
            output.write(request.getBytes(StandardCharsets.US_ASCII));
            output.flush();
            String headers = readHeaders(input);
            if (!headers.startsWith("HTTP/1.1 101")) throw new Exception("Socket rejected");
            open = true;
            while (open) {
                String text = readText(input);
                if (text == null) break;
                listener.onMessage(new JSONObject(text));
            }
        } catch (Exception ignored) {
        } finally {
            boolean wasOpen = open;
            close();
            if (wasOpen) listener.onClosed();
            else listener.onClosed();
        }
    }

    private String readHeaders(InputStream input) throws Exception {
        ByteArrayOutputStream buffer = new ByteArrayOutputStream();
        int previous = 0;
        int current;
        while ((current = input.read()) != -1) {
            buffer.write(current);
            if (previous == '\r' && current == '\n' && buffer.toString("ISO-8859-1").endsWith("\r\n\r\n")) break;
            previous = current;
        }
        return buffer.toString("ISO-8859-1");
    }

    private String readText(InputStream input) throws Exception {
        int first = input.read();
        if (first == -1) return null;
        int second = input.read();
        int opcode = first & 0x0F;
        long length = second & 0x7F;
        if (length == 126) length = ((input.read() & 0xFF) << 8) | (input.read() & 0xFF);
        else if (length == 127) {
            length = 0;
            for (int i = 0; i < 8; i++) length = (length << 8) | (input.read() & 0xFF);
        }
        boolean masked = (second & 0x80) != 0;
        byte[] mask = new byte[4];
        if (masked) readFully(input, mask);
        byte[] payload = new byte[(int) length];
        readFully(input, payload);
        if (masked) {
            for (int i = 0; i < payload.length; i++) payload[i] ^= mask[i % 4];
        }
        if (opcode == 0x8) return null;
        if (opcode == 0x9) {
            writeControl(0xA, payload);
            return "";
        }
        if (opcode != 0x1) return "";
        return new String(payload, StandardCharsets.UTF_8);
    }

    private void writeFrame(byte[] payload) throws Exception {
        ByteArrayOutputStream frame = new ByteArrayOutputStream();
        frame.write(0x81);
        byte[] mask = new byte[4];
        random.nextBytes(mask);
        if (payload.length < 126) {
            frame.write(0x80 | payload.length);
        } else {
            frame.write(0x80 | 126);
            frame.write((payload.length >> 8) & 0xFF);
            frame.write(payload.length & 0xFF);
        }
        frame.write(mask);
        for (int i = 0; i < payload.length; i++) frame.write(payload[i] ^ mask[i % 4]);
        output.write(frame.toByteArray());
        output.flush();
    }

    private void writeControl(int opcode, byte[] payload) throws Exception {
        ByteArrayOutputStream frame = new ByteArrayOutputStream();
        frame.write(0x80 | opcode);
        byte[] mask = new byte[4];
        random.nextBytes(mask);
        frame.write(0x80 | payload.length);
        frame.write(mask);
        for (int i = 0; i < payload.length; i++) frame.write(payload[i] ^ mask[i % 4]);
        synchronized (this) {
            if (output != null) {
                output.write(frame.toByteArray());
                output.flush();
            }
        }
    }

    private static void readFully(InputStream input, byte[] buffer) throws Exception {
        int offset = 0;
        while (offset < buffer.length) {
            int read = input.read(buffer, offset, buffer.length - offset);
            if (read < 0) throw new Exception("Socket closed");
            offset += read;
        }
    }
}
