package ir.watch.app;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.ByteArrayOutputStream;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;

final class Api {
    private final WatchApp app;

    Api(WatchApp app) {
        this.app = app;
    }

    JSONObject login(String username, String password) throws Exception {
        JSONObject body = new JSONObject();
        body.put("Username", username);
        body.put("Pw", password);
        JSONObject data = jellyfin("POST", "/Users/AuthenticateByName", body);
        return data;
    }

    void register(String username, String password, String displayName, String bio) throws Exception {
        JSONObject body = new JSONObject();
        body.put("username", username);
        body.put("password", password);
        body.put("displayName", displayName);
        body.put("bio", bio);
        social("POST", "/register", body);
    }

    JSONObject me() throws Exception {
        return social("GET", "/me", null);
    }

    JSONObject saveProfile(String displayName, String bio, JSONArray emojis) throws Exception {
        JSONObject body = new JSONObject();
        body.put("displayName", displayName);
        body.put("bio", bio);
        body.put("emojis", emojis);
        return social("PUT", "/me", body);
    }

    JSONArray movies() throws Exception {
        JSONObject data = jellyfin("GET", "/Users/" + app.userId + "/Items?IncludeItemTypes=Movie&Recursive=true&SortBy=SortName", null);
        return data.optJSONArray("Items") == null ? new JSONArray() : data.getJSONArray("Items");
    }

    JSONObject item(String itemId) throws Exception {
        return jellyfin("GET", "/Users/" + app.userId + "/Items/" + itemId + "?Fields=MediaStreams,MediaSources", null);
    }

    JSONObject rooms() throws Exception {
        return social("GET", "/rooms", null);
    }

    JSONObject createRoom(String name, String link) throws Exception {
        JSONObject body = new JSONObject();
        body.put("name", name);
        if (link != null && link.length() > 0) body.put("url", link);
        return social("POST", "/rooms", body);
    }

    JSONObject joinRoom(String roomId) throws Exception {
        return social("POST", "/rooms/" + roomId + "/join", new JSONObject());
    }

    void leaveRoom(String roomId) throws Exception {
        social("POST", "/rooms/" + roomId + "/leave", new JSONObject());
    }

    JSONObject setLibrarySource(String roomId, String itemId, String title) throws Exception {
        JSONObject body = new JSONObject();
        body.put("itemId", itemId);
        body.put("title", title);
        return social("POST", "/rooms/" + roomId + "/source", body);
    }

    JSONObject setLinkSource(String roomId, String link) throws Exception {
        JSONObject body = new JSONObject();
        body.put("url", link);
        return social("POST", "/rooms/" + roomId + "/source", body);
    }

    String subtitle(String itemId, String sourceId, int index) throws Exception {
        return text(WatchApp.BASE + "/jellyfin/Videos/" + itemId + "/" + sourceId + "/Subtitles/" + index + "/Stream.vtt", true);
    }

    byte[] avatar(String path) throws Exception {
        String url = path.startsWith("http") ? path : WatchApp.BASE + "/social" + path;
        HttpURLConnection connection = open(url, "GET", true);
        int status = connection.getResponseCode();
        if (status != 200) throw new Exception("Avatar unavailable");
        return readBytes(connection.getInputStream());
    }

    private JSONObject jellyfin(String method, String path, JSONObject body) throws Exception {
        return json(WatchApp.BASE + "/jellyfin" + path, method, body, true);
    }

    private JSONObject social(String method, String path, JSONObject body) throws Exception {
        return json(WatchApp.BASE + "/social" + path, method, body, app.signedIn() || path.equals("/register"));
    }

    private JSONObject json(String url, String method, JSONObject body, boolean auth) throws Exception {
        HttpURLConnection connection = open(url, method, auth);
        if (body != null) {
            connection.setDoOutput(true);
            connection.setRequestProperty("Content-Type", "application/json");
            byte[] bytes = body.toString().getBytes(StandardCharsets.UTF_8);
            connection.setFixedLengthStreamingMode(bytes.length);
            OutputStream output = connection.getOutputStream();
            output.write(bytes);
            output.close();
        }
        int status = connection.getResponseCode();
        InputStream stream = status >= 400 ? connection.getErrorStream() : connection.getInputStream();
        String text = stream == null ? "" : new String(readBytes(stream), StandardCharsets.UTF_8);
        JSONObject data = text.isEmpty() ? new JSONObject() : new JSONObject(text);
        if (status == 401) throw new Exception("Session expired");
        if (status >= 400) throw new Exception(data.optString("error", "Request failed"));
        return data;
    }

    private String text(String url, boolean auth) throws Exception {
        HttpURLConnection connection = open(url, "GET", auth);
        int status = connection.getResponseCode();
        if (status >= 400) throw new Exception("Could not load subtitles");
        return new String(readBytes(connection.getInputStream()), StandardCharsets.UTF_8);
    }

    private HttpURLConnection open(String url, String method, boolean auth) throws Exception {
        HttpURLConnection connection = (HttpURLConnection) new URL(url).openConnection();
        connection.setConnectTimeout(12000);
        connection.setReadTimeout(20000);
        connection.setRequestMethod(method);
        connection.setRequestProperty("Accept", "application/json");
        if (auth) {
            connection.setRequestProperty("Authorization", app.authHeader());
            connection.setRequestProperty("X-Emby-Token", app.token);
        }
        return connection;
    }

    private static byte[] readBytes(InputStream input) throws Exception {
        ByteArrayOutputStream output = new ByteArrayOutputStream();
        byte[] buffer = new byte[8192];
        int read;
        while ((read = input.read(buffer)) != -1) output.write(buffer, 0, read);
        input.close();
        return output.toByteArray();
    }
}
