package ir.watch.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

public class HomeActivity extends Activity implements WatchSocket.Listener {
    private WatchApp app;
    private Api api;
    private JSONArray rooms = new JSONArray();
    private JSONArray movies = new JSONArray();

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        app = (WatchApp) getApplication();
        api = new Api(app);
        if (!app.signedIn()) {
            startActivity(new Intent(this, LoginActivity.class));
            finish();
            return;
        }
        setContentView(R.layout.activity_home);
        String display = app.profile == null ? app.username : app.profile.optString("displayName", app.username);
        ((TextView) findViewById(R.id.homeHello)).setText(display);
        findViewById(R.id.homeProfile).setOnClickListener(view -> startActivity(new Intent(this, ProfileActivity.class)));
        findViewById(R.id.homeLogout).setOnClickListener(view -> {
            app.clearSession();
            startActivity(new Intent(this, LoginActivity.class));
            finish();
        });
        findViewById(R.id.createRoom).setOnClickListener(view -> askCreateRoom());
        loadLibrary();
        connect();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (app.signedIn() && (app.socket == null)) connect();
    }

    private void connect() {
        if (app.socket != null) app.socket.close();
        app.socket = new WatchSocket(app, this);
        app.socket.connect();
    }

    private void loadLibrary() {
        new Thread(() -> {
            try {
                movies = api.movies();
                runOnUiThread(this::renderMovies);
            } catch (Exception error) {
                runOnUiThread(() -> toast(error.getMessage()));
            }
        }).start();
    }

    private void askCreateRoom() {
        LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(36, 12, 36, 0);
        EditText name = new EditText(this);
        name.setHint("Room name");
        EditText link = new EditText(this);
        link.setHint("Direct video link, optional");
        box.addView(name);
        box.addView(link);
        new AlertDialog.Builder(this)
            .setTitle("Create room")
            .setView(box)
            .setNegativeButton("Cancel", null)
            .setPositiveButton("Create", (dialog, which) -> createRoom(
                name.getText().toString().trim(),
                link.getText().toString().trim()
            ))
            .show();
    }

    private void createRoom(String name, String link) {
        new Thread(() -> {
            try {
                JSONObject data = api.createRoom(name, link);
                openRoom(data.getJSONObject("room"));
            } catch (Exception error) {
                runOnUiThread(() -> toast(error.getMessage()));
            }
        }).start();
    }

    private void join(String roomId) {
        new Thread(() -> {
            try {
                JSONObject data = api.joinRoom(roomId);
                openRoom(data.getJSONObject("room"));
            } catch (Exception error) {
                runOnUiThread(() -> toast(error.getMessage()));
            }
        }).start();
    }

    private void playMovie(JSONObject item) {
        new Thread(() -> {
            try {
                JSONObject created = api.createRoom(item.optString("Name"), "");
                JSONObject room = created.getJSONObject("room");
                JSONObject sourced = api.setLibrarySource(room.getString("id"), item.getString("Id"), item.optString("Name"));
                openRoom(sourced.getJSONObject("room"));
            } catch (Exception error) {
                runOnUiThread(() -> toast(error.getMessage()));
            }
        }).start();
    }

    private void openRoom(JSONObject room) {
        runOnUiThread(() -> {
            Intent intent = new Intent(this, RoomActivity.class);
            intent.putExtra("room", room.toString());
            startActivity(intent);
        });
    }

    @Override
    public void onMessage(JSONObject message) {
        String type = message.optString("type");
        runOnUiThread(() -> {
            if ("hello".equals(type) || "rooms".equals(type)) {
                rooms = message.optJSONArray("rooms");
                if (rooms == null) rooms = new JSONArray();
                renderRooms();
            }
            if ("hello".equals(type) || "presence".equals(type) || "voice".equals(type)) {
                renderPeople(message.optJSONArray("people"));
            }
            if ("hello".equals(type) && message.optJSONObject("room") != null) {
                openRoom(message.optJSONObject("room"));
            }
            if ("room-closed".equals(type)) toast("A room was closed");
        });
    }

    @Override
    public void onClosed() {
        runOnUiThread(() -> {
            if (!isFinishing() && app.signedIn()) {
                findViewById(R.id.homeMeta).postDelayed(this::connect, 1200);
            }
        });
    }

    private void renderRooms() {
        LinearLayout list = findViewById(R.id.roomList);
        list.removeAllViews();
        JSONObject live = null;
        for (int i = 0; i < rooms.length(); i++) {
            JSONObject room = rooms.optJSONObject(i);
            if (room == null) continue;
            if (live == null && room.optString("title").length() > 0) live = room;
            list.addView(row(room.optString("name"), room.optInt("memberCount") + " watching · " + room.optString("title", "Waiting"), () -> join(room.optString("id"))));
        }
        findViewById(R.id.roomEmpty).setVisibility(rooms.length() == 0 ? View.VISIBLE : View.GONE);
        View now = findViewById(R.id.nowCard);
        if (live == null) {
            now.setVisibility(View.GONE);
        } else {
            now.setVisibility(View.VISIBLE);
            ((TextView) findViewById(R.id.nowTitle)).setText(live.optString("title"));
            String roomId = live.optString("id");
            findViewById(R.id.nowJoin).setOnClickListener(view -> join(roomId));
        }
    }

    private void renderMovies() {
        LinearLayout list = findViewById(R.id.movieList);
        list.removeAllViews();
        for (int i = 0; i < movies.length(); i++) {
            JSONObject item = movies.optJSONObject(i);
            if (item == null) continue;
            String name = item.optString("Name");
            if (name.startsWith("dexter")) continue;
            list.addView(row(name, "Play together", () -> playMovie(item)));
        }
    }

    private void renderPeople(JSONArray people) {
        LinearLayout list = findViewById(R.id.peopleList);
        list.removeAllViews();
        int count = people == null ? 0 : people.length();
        ((TextView) findViewById(R.id.homeMeta)).setText(count + " online");
        if (people == null) return;
        for (int i = 0; i < people.length(); i++) {
            JSONObject person = people.optJSONObject(i);
            if (person == null) continue;
            String watching = person.optString("watching");
            list.addView(row(person.optString("displayName", person.optString("username")), watching.isEmpty() ? "Online" : watching, null));
        }
    }

    private View row(String title, String meta, Runnable action) {
        LinearLayout row = new LinearLayout(this);
        row.setOrientation(LinearLayout.VERTICAL);
        row.setBackgroundResource(R.drawable.card);
        row.setPadding(28, 22, 28, 22);
        LinearLayout.LayoutParams params = new LinearLayout.LayoutParams(
            LinearLayout.LayoutParams.MATCH_PARENT,
            LinearLayout.LayoutParams.WRAP_CONTENT
        );
        params.topMargin = 10;
        row.setLayoutParams(params);
        TextView name = new TextView(this);
        name.setText(title);
        name.setTextColor(Color.parseColor("#F2F3F5"));
        name.setTextSize(16);
        TextView detail = new TextView(this);
        detail.setText(meta);
        detail.setTextColor(Color.parseColor("#949BA4"));
        row.addView(name);
        row.addView(detail);
        if (action != null) row.setOnClickListener(view -> action.run());
        return row;
    }

    private void toast(String text) {
        Toast.makeText(this, text == null ? "Something went wrong" : text, Toast.LENGTH_SHORT).show();
    }
}
