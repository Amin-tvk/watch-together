package ir.watch.app;

import android.app.Application;

import org.json.JSONObject;

public class WatchApp extends Application {
    static final String BASE = "https://212.80.24.140:8443";

    String token = "";
    String userId = "";
    String username = "";
    String deviceId = "";
    JSONObject profile;
    WatchSocket socket;

    @Override
    public void onCreate() {
        super.onCreate();
        deviceId = SecureStore.deviceId(this);
        JSONObject saved = SecureStore.load(this);
        if (saved != null) {
            token = saved.optString("token");
            userId = saved.optString("userId");
            username = saved.optString("name");
            if (saved.optString("deviceId").length() > 0) deviceId = saved.optString("deviceId");
        }
    }

    boolean signedIn() {
        return token != null && token.length() > 0 && userId.length() > 0;
    }

    void saveSession(String nextToken, String nextUser, String nextName) {
        token = nextToken;
        userId = nextUser;
        username = nextName;
        SecureStore.save(this, token, userId, username, deviceId);
    }

    void clearSession() {
        token = "";
        userId = "";
        username = "";
        profile = null;
        if (socket != null) socket.close();
        socket = null;
        SecureStore.clear(this);
    }

    String authHeader() {
        String base = "MediaBrowser Client=\"Watch\", Device=\"Android\", DeviceId=\"" + deviceId + "\", Version=\"2.0\"";
        if (token == null || token.isEmpty()) return base;
        return base + ", Token=\"" + token + "\"";
    }
}
