package ir.watch.app;

import android.app.Activity;
import android.content.Intent;
import android.graphics.Color;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.TextView;

import org.json.JSONArray;
import org.json.JSONObject;

import java.util.ArrayList;
import java.util.List;

public class ProfileActivity extends Activity {
    private final String[] choices = {"kitty", "melody", "😀", "😂", "😍", "😎", "🥳", "❤️", "🔥", "⭐"};
    private final List<String> chosen = new ArrayList<>();
    private WatchApp app;
    private Api api;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        app = (WatchApp) getApplication();
        api = new Api(app);
        setContentView(R.layout.activity_profile);
        boolean setup = getIntent().getBooleanExtra("setup", false);
        ((TextView) findViewById(R.id.profileTitle)).setText(setup ? "Create your profile" : "My profile");
        JSONObject profile = app.profile;
        if (profile != null) {
            ((EditText) findViewById(R.id.profileName)).setText(profile.optString("displayName"));
            ((EditText) findViewById(R.id.profileBio)).setText(profile.optString("bio"));
            JSONArray emojis = profile.optJSONArray("emojis");
            if (emojis != null) {
                for (int i = 0; i < emojis.length(); i++) chosen.add(emojis.optString(i));
            }
        }
        renderChoices();
        findViewById(R.id.profileSave).setOnClickListener(view -> save(setup));
    }

    private void renderChoices() {
        LinearLayout row = findViewById(R.id.emojiRow);
        row.removeAllViews();
        for (String choice : choices) {
            Button button = new Button(this);
            button.setAllCaps(false);
            button.setText(label(choice));
            button.setTextColor(Color.WHITE);
            button.setBackgroundColor(chosen.contains(choice) ? Color.parseColor("#5865F2") : Color.parseColor("#1C1E26"));
            button.setOnClickListener(view -> {
                if (chosen.contains(choice)) chosen.remove(choice);
                else if (chosen.size() < 4) chosen.add(choice);
                renderChoices();
            });
            row.addView(button);
        }
    }

    private String label(String choice) {
        if ("kitty".equals(choice)) return "Kitty";
        if ("melody".equals(choice)) return "Melody";
        return choice;
    }

    private void save(boolean setup) {
        String name = ((EditText) findViewById(R.id.profileName)).getText().toString().trim();
        String bio = ((EditText) findViewById(R.id.profileBio)).getText().toString().trim();
        TextView error = findViewById(R.id.profileError);
        Button save = findViewById(R.id.profileSave);
        save.setEnabled(false);
        new Thread(() -> {
            try {
                JSONArray emojis = new JSONArray();
                for (String item : chosen) emojis.put(item);
                app.profile = api.saveProfile(name, bio, emojis);
                runOnUiThread(() -> {
                    startActivity(new Intent(this, HomeActivity.class));
                    finish();
                });
            } catch (Exception failure) {
                runOnUiThread(() -> {
                    save.setEnabled(true);
                    error.setText(failure.getMessage());
                    error.setVisibility(View.VISIBLE);
                });
            }
        }).start();
    }
}
