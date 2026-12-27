package ir.watch.app;

import android.app.Activity;
import android.app.AlertDialog;
import android.media.MediaPlayer;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.HashMap;
import java.util.List;
import java.util.Map;

public class RoomActivity extends Activity implements WatchSocket.Listener, SurfaceHolder.Callback {
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final List<Cue> cues = new ArrayList<>();
    private WatchApp app;
    private Api api;
    private JSONObject room;
    private MediaPlayer player;
    private SurfaceHolder surface;
    private WatchSocket socket;
    private String itemId = "";
    private String quality = "original";
    private int sourceHeight;
    private double libraryDuration;
    private double streamOffset;
    private boolean applyingRemote;
    private boolean seeking;
    private boolean prepared;
    private JSONObject remotePlayback;
    private long remoteAt;
    private String playbackSessionId = "";
    private final Runnable ticker = new Runnable() {
        @Override
        public void run() {
            paint();
            followRemote();
            handler.postDelayed(this, 400);
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        app = (WatchApp) getApplication();
        api = new Api(app);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        setContentView(R.layout.activity_room);
        try {
            room = new JSONObject(getIntent().getStringExtra("room"));
        } catch (Exception error) {
            finish();
            return;
        }
        SurfaceView view = findViewById(R.id.surface);
        surface = view.getHolder();
        surface.addCallback(this);
        bindControls();
        renderRoom(room);
        socket = new WatchSocket(app, this);
        socket.connect();
        handler.post(ticker);
    }

    private void bindControls() {
        findViewById(R.id.roomBack).setOnClickListener(view -> finish());
        findViewById(R.id.roomLeave).setOnClickListener(view -> leave());
        findViewById(R.id.playToggle).setOnClickListener(view -> togglePlay());
        findViewById(R.id.centerPlay).setOnClickListener(view -> togglePlay());
        findViewById(R.id.skipBack).setOnClickListener(view -> skip(-10));
        findViewById(R.id.skipForward).setOnClickListener(view -> skip(10));
        findViewById(R.id.qualityButton).setOnClickListener(view -> chooseQuality());
        findViewById(R.id.subsButton).setOnClickListener(view -> chooseSubtitle());
        findViewById(R.id.roomChat).setOnClickListener(view -> {
            View panel = findViewById(R.id.chatPanel);
            panel.setVisibility(panel.getVisibility() == View.VISIBLE ? View.GONE : View.VISIBLE);
        });
        findViewById(R.id.chatSend).setOnClickListener(view -> sendChat());
        findViewById(R.id.surface).setOnClickListener(view -> toggleChrome());
        ((SeekBar) findViewById(R.id.seek)).setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {}
            @Override public void onStartTrackingTouch(SeekBar seekBar) { seeking = true; }
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                seeking = false;
                double duration = duration();
                if (duration > 0) seekTo(duration * seekBar.getProgress() / 1000.0);
                publish();
            }
        });
    }

    private void renderRoom(JSONObject next) {
        room = next;
        ((TextView) findViewById(R.id.roomTitle)).setText(next.optString("title", next.optString("name")));
        ((TextView) findViewById(R.id.roomStatus)).setText(next.optInt("memberCount") + " in " + next.optString("name"));
        remotePlayback = next.optJSONObject("playback");
        remoteAt = System.currentTimeMillis();
        JSONArray messages = next.optJSONArray("messages");
        LinearLayout log = findViewById(R.id.chatLog);
        log.removeAllViews();
        if (messages != null) {
            for (int i = 0; i < messages.length(); i++) addChat(messages.optJSONObject(i));
        }
        loadSource();
    }

    private void loadSource() {
        JSONObject source = room.optJSONObject("source");
        releasePlayer();
        cues.clear();
        itemId = "";
        libraryDuration = 0;
        streamOffset = 0;
        quality = "original";
        if (source == null) {
            notice("Waiting for a video");
            return;
        }
        if ("library".equals(source.optString("kind"))) {
            itemId = source.optString("itemId");
            new Thread(() -> {
                try {
                    JSONObject item = api.item(itemId);
                    if (item.optLong("RunTimeTicks") > 0) libraryDuration = item.optLong("RunTimeTicks") / 10000000.0;
                    JSONArray streams = item.optJSONArray("MediaStreams");
                    String sourceId = itemId;
                    JSONArray sources = item.optJSONArray("MediaSources");
                    if (sources != null && sources.length() > 0) sourceId = sources.optJSONObject(0).optString("Id", itemId);
                    int chosen = -1;
                    List<String> labels = new ArrayList<>();
                    List<Integer> indexes = new ArrayList<>();
                    if (streams != null) {
                        for (int i = 0; i < streams.length(); i++) {
                            JSONObject stream = streams.optJSONObject(i);
                            if (stream == null) continue;
                            if ("Video".equals(stream.optString("Type"))) sourceHeight = stream.optInt("Height");
                            if ("Subtitle".equals(stream.optString("Type"))) {
                                labels.add(stream.optString("DisplayTitle", "Subtitle"));
                                indexes.add(stream.optInt("Index"));
                                if (chosen < 0 && (stream.optBoolean("IsDefault") || stream.optBoolean("IsForced"))) {
                                    chosen = indexes.size() - 1;
                                }
                            }
                        }
                    }
                    subtitleChoices = labels;
                    subtitleIndexes = indexes;
                    subtitleSource = sourceId;
                    if (!indexes.isEmpty()) loadSubtitle(chosen >= 0 ? chosen : 0);
                } catch (Exception ignored) {
                }
                runOnUiThread(this::startPlayer);
            }).start();
        } else {
            startPlayer();
        }
    }

    private List<String> subtitleChoices = new ArrayList<>();
    private List<Integer> subtitleIndexes = new ArrayList<>();
    private String subtitleSource = "";
    private int activeSubtitle = -1;

    private void startPlayer() {
        if (surface == null || surface.getSurface() == null || !surface.getSurface().isValid()) return;
        try {
            releasePlayer();
            player = new MediaPlayer();
            player.setSurface(surface.getSurface());
            Map<String, String> headers = new HashMap<>();
            headers.put("Authorization", app.authHeader());
            headers.put("X-Emby-Token", app.token);
            player.setDataSource(this, android.net.Uri.parse(streamUrl()), headers);
            player.setOnPreparedListener(media -> {
                prepared = true;
                double target = expectedPosition();
                if (target > 0.4) media.seekTo((int) Math.round((target - streamOffset) * 1000));
                if (remotePlayback == null || !remotePlayback.optBoolean("paused", true)) media.start();
                paint();
            });
            player.setOnErrorListener((media, what, extra) -> {
                notice("Could not play this video");
                return true;
            });
            player.prepareAsync();
            notice("Loading");
        } catch (Exception error) {
            notice("Could not open the video");
        }
    }

    private String streamUrl() {
        JSONObject source = room.optJSONObject("source");
        if (source != null && "library".equals(source.optString("kind"))) {
            if ("original".equals(quality)) {
                return WatchApp.BASE + "/jellyfin/Videos/" + itemId + "/stream.mp4?Static=true";
            }
            int height = Integer.parseInt(quality);
            int width = height >= 1080 ? 1920 : height >= 720 ? 1280 : height >= 480 ? 854 : 640;
            int bitrate = height >= 1080 ? 8000000 : height >= 720 ? 4000000 : height >= 480 ? 1500000 : 800000;
            return WatchApp.BASE + "/jellyfin/Videos/" + itemId
                + "/stream.mp4?Static=false&VideoCodec=h264&AudioCodec=aac&VideoBitrate=" + bitrate
                + "&AudioBitrate=128000&MaxStreamingBitrate=" + bitrate
                + "&MaxWidth=" + width + "&MaxHeight=" + height
                + "&PlaySessionId=" + itemId + "-" + quality + "-" + System.currentTimeMillis()
                + "&MediaSourceId=" + itemId;
        }
        String url = WatchApp.BASE + "/social/rooms/" + room.optString("id") + "/stream";
        if (!"original".equals(quality)) url += "?quality=" + quality;
        return url;
    }

    private void togglePlay() {
        if (player == null || !prepared) return;
        if (player.isPlaying()) player.pause();
        else player.start();
        publish();
        paint();
    }

    private void skip(int seconds) {
        seekTo(position() + seconds);
        publish();
    }

    private void seekTo(double seconds) {
        if (player == null || !prepared) return;
        double local = Math.max(0, seconds - streamOffset);
        player.seekTo((int) Math.round(local * 1000));
    }

    private double position() {
        if (player == null || !prepared) return streamOffset;
        return streamOffset + player.getCurrentPosition() / 1000.0;
    }

    private double duration() {
        if (libraryDuration > 0) return libraryDuration;
        if (player == null || !prepared) return 0;
        return streamOffset + Math.max(0, player.getDuration()) / 1000.0;
    }

    private void paint() {
        boolean playing = player != null && prepared && player.isPlaying();
        ((Button) findViewById(R.id.playToggle)).setText(playing ? "Pause" : "Play");
        ((Button) findViewById(R.id.centerPlay)).setText(playing ? "Pause" : "Play");
        double duration = duration();
        double position = position();
        ((TextView) findViewById(R.id.timeLabel)).setText(format(position) + " / " + format(duration));
        if (!seeking && duration > 0) {
            ((SeekBar) findViewById(R.id.seek)).setProgress((int) Math.round(position / duration * 1000));
        }
        ((Button) findViewById(R.id.qualityButton)).setText("original".equals(quality) ? "Auto" : quality + "p");
        paintSubtitle(position);
    }

    private void paintSubtitle(double position) {
        TextView view = findViewById(R.id.subtitle);
        Cue found = null;
        for (Cue cue : cues) {
            if (position >= cue.start && position <= cue.end) found = cue;
        }
        view.setVisibility(found == null ? View.GONE : View.VISIBLE);
        view.setText(found == null ? "" : found.text);
    }

    private void chooseQuality() {
        List<String> labels = new ArrayList<>();
        List<String> values = new ArrayList<>();
        labels.add("Original");
        values.add("original");
        int[] steps = {1080, 720, 480, 360};
        for (int step : steps) {
            if (sourceHeight == 0 || step < sourceHeight) {
                labels.add(step + "p");
                values.add(String.valueOf(step));
            }
        }
        new AlertDialog.Builder(this)
            .setTitle("Quality")
            .setItems(labels.toArray(new String[0]), (dialog, which) -> {
                double keep = position();
                boolean paused = player == null || !player.isPlaying();
                quality = values.get(which);
                streamOffset = "original".equals(quality) ? 0 : keep;
                startPlayer();
                if (paused && player != null) player.pause();
            })
            .show();
    }

    private void chooseSubtitle() {
        if (subtitleChoices.isEmpty()) {
            notice("No subtitles");
            return;
        }
        List<String> labels = new ArrayList<>();
        labels.add("Off");
        labels.addAll(subtitleChoices);
        new AlertDialog.Builder(this)
            .setTitle("Subtitles")
            .setItems(labels.toArray(new String[0]), (dialog, which) -> {
                if (which == 0) {
                    activeSubtitle = -1;
                    cues.clear();
                } else {
                    loadSubtitle(which - 1);
                }
            })
            .show();
    }

    private void loadSubtitle(int choice) {
        activeSubtitle = choice;
        new Thread(() -> {
            try {
                String vtt = api.subtitle(itemId, subtitleSource, subtitleIndexes.get(choice));
                List<Cue> parsed = parseVtt(vtt);
                runOnUiThread(() -> {
                    cues.clear();
                    cues.addAll(parsed);
                });
            } catch (Exception error) {
                runOnUiThread(() -> notice("Could not load subtitles"));
            }
        }).start();
    }

    private void sendChat() {
        EditText input = findViewById(R.id.chatText);
        String text = input.getText().toString().trim();
        if (text.isEmpty() || socket == null) return;
        try {
            JSONObject payload = new JSONObject();
            payload.put("type", "chat");
            payload.put("text", text);
            socket.send(payload);
            input.setText("");
        } catch (Exception ignored) {
        }
    }

    private void addChat(JSONObject message) {
        if (message == null) return;
        TextView line = new TextView(this);
        line.setText(message.optString("name") + "  " + message.optString("text"));
        line.setTextColor(0xFFF2F3F5);
        line.setPadding(0, 8, 0, 8);
        ((LinearLayout) findViewById(R.id.chatLog)).addView(line);
    }

    private void publish() {
        if (socket == null || applyingRemote || player == null) return;
        try {
            JSONObject payload = new JSONObject();
            payload.put("type", "playback");
            payload.put("paused", !player.isPlaying());
            payload.put("position", position());
            if (room != null) {
                payload.put("roomId", room.optString("id"));
                if (room.has("sourceVersion")) payload.put("sourceVersion", room.optInt("sourceVersion"));
            }
            socket.send(payload);
        } catch (Exception ignored) {
        }
    }

    private void followRemote() {
        if (player == null || !prepared || remotePlayback == null || applyingRemote) return;
        String senderSession = remotePlayback.optString("sessionId", "");
        if (!senderSession.isEmpty()) {
            if (senderSession.equals(playbackSessionId)) return;
        } else if (!remotePlayback.has("version") && app.userId.equals(remotePlayback.optString("by"))) {
            return;
        }
        double target = expectedPosition();
        applyingRemote = true;
        if (Math.abs(position() - target) > 1.5) seekTo(target);
        boolean paused = remotePlayback.optBoolean("paused", true);
        if (paused && player.isPlaying()) player.pause();
        if (!paused && !player.isPlaying()) player.start();
        handler.postDelayed(() -> applyingRemote = false, 250);
    }

    private double expectedPosition() {
        if (remotePlayback == null) return 0;
        double base = remotePlayback.optDouble("position", 0);
        if (remotePlayback.optBoolean("paused", true)) return base;
        return base + (System.currentTimeMillis() - remoteAt) / 1000.0;
    }

    private void toggleChrome() {
        int next = findViewById(R.id.roomChrome).getVisibility() == View.VISIBLE ? View.GONE : View.VISIBLE;
        findViewById(R.id.roomChrome).setVisibility(next);
        findViewById(R.id.roomTop).setVisibility(next);
        findViewById(R.id.centerControls).setVisibility(next);
    }

    private void leave() {
        new Thread(() -> {
            try {
                api.leaveRoom(room.optString("id"));
            } catch (Exception ignored) {
            }
            runOnUiThread(this::finish);
        }).start();
    }

    private void notice(String text) {
        TextView view = findViewById(R.id.roomNotice);
        view.setText(text);
        view.setVisibility(View.VISIBLE);
        handler.postDelayed(() -> view.setVisibility(View.GONE), 1800);
    }

    private void releasePlayer() {
        prepared = false;
        if (player != null) {
            player.release();
            player = null;
        }
    }

    @Override
    public void surfaceCreated(SurfaceHolder holder) {
        surface = holder;
        JSONObject source = room == null ? null : room.optJSONObject("source");
        if (source == null || player != null) return;
        if ("library".equals(source.optString("kind")) && itemId.isEmpty()) return;
        startPlayer();
    }

    @Override public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {}

    @Override
    public void surfaceDestroyed(SurfaceHolder holder) {
        releasePlayer();
    }

    @Override
    public void onMessage(JSONObject message) {
        String type = message.optString("type");
        runOnUiThread(() -> {
            if ("hello".equals(type)) {
                playbackSessionId = message.optString("sessionId", "");
                JSONObject next = message.optJSONObject("room");
                if (next != null && room != null && room.optString("id").equals(next.optString("id"))) {
                    boolean changed = room.optInt("sourceVersion", 0) != next.optInt("sourceVersion", 0)
                        || !String.valueOf(room.optJSONObject("source")).equals(String.valueOf(next.optJSONObject("source")));
                    if (changed) renderRoom(next);
                    else {
                        room = next;
                        remotePlayback = next.optJSONObject("playback");
                        remoteAt = System.currentTimeMillis();
                    }
                }
            }
            if ("room".equals(type) && room != null && message.optJSONObject("room") != null
                && room.optString("id").equals(message.optJSONObject("room").optString("id"))) {
                JSONObject next = message.optJSONObject("room");
                if (next.optInt("sourceVersion", 0) < room.optInt("sourceVersion", 0)) return;
                String before = String.valueOf(room.optJSONObject("source"));
                String after = String.valueOf(next.optJSONObject("source"));
                boolean changed = !before.equals(after)
                    || room.optInt("sourceVersion", 0) != next.optInt("sourceVersion", 0);
                room = next;
                ((TextView) findViewById(R.id.roomStatus)).setText(next.optInt("memberCount") + " in " + next.optString("name"));
                if (changed) renderRoom(next);
            }
            if ("playback".equals(type) && room != null && room.optString("id").equals(message.optString("roomId"))) {
                JSONObject nextPlayback = message.optJSONObject("playback");
                if (nextPlayback == null) return;
                if (nextPlayback.has("sourceVersion")
                    && nextPlayback.optInt("sourceVersion") != room.optInt("sourceVersion", 0)) return;
                if (remotePlayback != null && nextPlayback.has("version") && remotePlayback.has("version")
                    && nextPlayback.optInt("version") < remotePlayback.optInt("version")) return;
                remotePlayback = nextPlayback;
                remoteAt = System.currentTimeMillis();
            }
            if ("chat".equals(type)) addChat(message.optJSONObject("message"));
            if ("room-closed".equals(type) && room.optString("id").equals(message.optString("roomId"))) finish();
        });
    }

    @Override
    public void onClosed() {}

    @Override
    protected void onDestroy() {
        handler.removeCallbacksAndMessages(null);
        if (socket != null) socket.close();
        releasePlayer();
        super.onDestroy();
    }

    private static String format(double seconds) {
        int total = Math.max(0, (int) seconds);
        int mins = total / 60;
        int secs = total % 60;
        return String.format("%02d:%02d", mins, secs);
    }

    private static List<Cue> parseVtt(String text) {
        List<Cue> cues = new ArrayList<>();
        String[] blocks = text.replace("\r", "").split("\n\n");
        for (String block : blocks) {
            String[] lines = block.split("\n");
            int timeLine = -1;
            for (int i = 0; i < lines.length; i++) if (lines[i].contains("-->")) timeLine = i;
            if (timeLine < 0) continue;
            String[] parts = lines[timeLine].split("-->");
            StringBuilder body = new StringBuilder();
            for (int i = timeLine + 1; i < lines.length; i++) {
                if (body.length() > 0) body.append('\n');
                body.append(lines[i].replaceAll("<[^>]+>", "").trim());
            }
            if (body.length() == 0) continue;
            cues.add(new Cue(stamp(parts[0]), stamp(parts[1].trim().split(" ")[0]), body.toString()));
        }
        return cues;
    }

    private static double stamp(String value) {
        String[] parts = value.trim().replace(',', '.').split(":");
        double total = 0;
        for (String part : parts) total = total * 60 + Double.parseDouble(part);
        return total;
    }

    private static final class Cue {
        final double start;
        final double end;
        final String text;
        Cue(double start, double end, String text) {
            this.start = start;
            this.end = end;
            this.text = text;
        }
    }
}
