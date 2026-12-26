package ir.watch.app;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.view.View;
import android.widget.Button;
import android.widget.EditText;
import android.widget.TextView;

import org.json.JSONObject;

public class LoginActivity extends Activity {
    private boolean registerMode;
    private WatchApp app;
    private Api api;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        app = (WatchApp) getApplication();
        api = new Api(app);
        if (app.signedIn()) {
            openNext();
            return;
        }
        setContentView(R.layout.activity_login);
        Button submit = findViewById(R.id.loginSubmit);
        Button toggle = findViewById(R.id.loginSwitch);
        submit.setOnClickListener(view -> submit());
        toggle.setOnClickListener(view -> {
            registerMode = !registerMode;
            findViewById(R.id.displayName).setVisibility(registerMode ? View.VISIBLE : View.GONE);
            ((TextView) findViewById(R.id.loginTitle)).setText(registerMode ? "Create account" : "Welcome back");
            ((TextView) findViewById(R.id.loginLead)).setText(registerMode
                ? "Pick a username and the name friends will see."
                : "Sign in to your private watch server.");
            submit.setText(registerMode ? "Register" : "Log in");
            toggle.setText(registerMode ? "Already have an account? Log in" : "Need an account? Register");
        });
    }

    private void submit() {
        String username = ((EditText) findViewById(R.id.username)).getText().toString().trim();
        String password = ((EditText) findViewById(R.id.password)).getText().toString();
        String display = ((EditText) findViewById(R.id.displayName)).getText().toString().trim();
        TextView error = findViewById(R.id.loginError);
        Button submit = findViewById(R.id.loginSubmit);
        error.setVisibility(View.GONE);
        submit.setEnabled(false);
        submit.setText(registerMode ? "Creating..." : "Signing in...");
        new Thread(() -> {
            try {
                if (registerMode) api.register(username, password, display, "");
                JSONObject data = api.login(username, password);
                JSONObject user = data.getJSONObject("User");
                app.saveSession(data.getString("AccessToken"), user.getString("Id"), user.getString("Name"));
                runOnUiThread(this::openNext);
            } catch (Exception failure) {
                runOnUiThread(() -> {
                    submit.setEnabled(true);
                    submit.setText(registerMode ? "Register" : "Log in");
                    error.setText(failure.getMessage() == null ? "Could not sign in" : failure.getMessage());
                    error.setVisibility(View.VISIBLE);
                });
            }
        }).start();
    }

    private void openNext() {
        new Thread(() -> {
            try {
                JSONObject profile = api.me();
                app.profile = profile;
                runOnUiThread(() -> {
                    Intent intent = new Intent(this, profile.optBoolean("complete") ? HomeActivity.class : ProfileActivity.class);
                    if (!profile.optBoolean("complete")) intent.putExtra("setup", true);
                    startActivity(intent);
                    finish();
                });
            } catch (Exception failure) {
                app.clearSession();
                runOnUiThread(() -> {
                    if (findViewById(R.id.loginSubmit) == null) recreate();
                });
            }
        }).start();
    }
}
