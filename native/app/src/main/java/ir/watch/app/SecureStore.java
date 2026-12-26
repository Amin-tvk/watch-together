package ir.watch.app;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;

import org.json.JSONObject;

import java.nio.ByteBuffer;
import java.security.KeyStore;

import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;

final class SecureStore {
    private static final String PREFS = "watch_secure";
    private static final String KEY_ALIAS = "watch_session_key";

    private SecureStore() {}

    static void save(Context context, String token, String userId, String name, String deviceId) {
        try {
            JSONObject json = new JSONObject();
            json.put("token", token);
            json.put("userId", userId);
            json.put("name", name);
            json.put("deviceId", deviceId);
            prefs(context).edit().putString("session", encrypt(json.toString())).apply();
        } catch (Exception ignored) {
            prefs(context).edit().clear().apply();
        }
    }

    static JSONObject load(Context context) {
        String packed = prefs(context).getString("session", "");
        if (packed.isEmpty()) return null;
        try {
            return new JSONObject(decrypt(packed));
        } catch (Exception error) {
            clear(context);
            return null;
        }
    }

    static void clear(Context context) {
        prefs(context).edit().clear().apply();
    }

    static String deviceId(Context context) {
        JSONObject session = load(context);
        if (session != null && session.optString("deviceId").length() > 0) {
            return session.optString("deviceId");
        }
        String existing = prefs(context).getString("device", "");
        if (!existing.isEmpty()) return existing;
        String created = Long.toHexString(System.currentTimeMillis()) + Long.toHexString(Double.doubleToLongBits(Math.random()));
        prefs(context).edit().putString("device", created).apply();
        return created;
    }

    private static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
    }

    private static SecretKey key() throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (!store.containsAlias(KEY_ALIAS)) {
            KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
            generator.init(new KeyGenParameterSpec.Builder(
                KEY_ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT
            ).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE)
                .build());
            generator.generateKey();
        }
        return ((KeyStore.SecretKeyEntry) store.getEntry(KEY_ALIAS, null)).getSecretKey();
    }

    private static String encrypt(String plain) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key());
        byte[] iv = cipher.getIV();
        byte[] encrypted = cipher.doFinal(plain.getBytes("UTF-8"));
        ByteBuffer buffer = ByteBuffer.allocate(4 + iv.length + encrypted.length);
        buffer.putInt(iv.length);
        buffer.put(iv);
        buffer.put(encrypted);
        return Base64.encodeToString(buffer.array(), Base64.NO_WRAP);
    }

    private static String decrypt(String packed) throws Exception {
        byte[] all = Base64.decode(packed, Base64.NO_WRAP);
        ByteBuffer buffer = ByteBuffer.wrap(all);
        int ivLength = buffer.getInt();
        byte[] iv = new byte[ivLength];
        buffer.get(iv);
        byte[] encrypted = new byte[buffer.remaining()];
        buffer.get(encrypted);
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, key(), new GCMParameterSpec(128, iv));
        return new String(cipher.doFinal(encrypted), "UTF-8");
    }
}
