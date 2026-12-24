package local.credits.indicator;

import android.content.Context;
import android.content.SharedPreferences;
import android.security.keystore.KeyGenParameterSpec;
import android.security.keystore.KeyProperties;
import android.util.Base64;
import java.nio.charset.StandardCharsets;
import java.security.KeyStore;
import java.util.regex.Matcher;
import java.util.regex.Pattern;
import javax.crypto.Cipher;
import javax.crypto.KeyGenerator;
import javax.crypto.SecretKey;
import javax.crypto.spec.GCMParameterSpec;
import org.json.JSONObject;

final class Credentials {
    private static final String ALIAS = "quota-feishu-credentials";
    private static final Pattern BASE_LINK = Pattern.compile("/base/([A-Za-z0-9]+)(?=[/?#]|$)");
    final String appId;
    final String secret;
    final String base;

    Credentials(String appId, String secret, String base) {
        this.appId = appId.trim();
        this.secret = secret.trim();
        String input = base.trim();
        Matcher match = BASE_LINK.matcher(input);
        this.base = match.find() ? match.group(1) : input;
        if (!this.appId.matches("[A-Za-z0-9_]+") || this.secret.isEmpty()
                || !this.base.matches("[A-Za-z0-9]+")) {
            throw new IllegalArgumentException("请填写 App ID、App Secret 和 Base 链接或 token");
        }
    }

    private static SharedPreferences prefs(Context context) {
        return context.getSharedPreferences("feishu", Context.MODE_PRIVATE);
    }

    private static SecretKey key(boolean create) throws Exception {
        KeyStore store = KeyStore.getInstance("AndroidKeyStore");
        store.load(null);
        if (store.containsAlias(ALIAS)) return (SecretKey) store.getKey(ALIAS, null);
        if (!create) throw new IllegalStateException("凭据密钥不可用");
        KeyGenerator generator = KeyGenerator.getInstance(KeyProperties.KEY_ALGORITHM_AES, "AndroidKeyStore");
        generator.init(new KeyGenParameterSpec.Builder(ALIAS,
                KeyProperties.PURPOSE_ENCRYPT | KeyProperties.PURPOSE_DECRYPT)
                .setKeySize(256).setBlockModes(KeyProperties.BLOCK_MODE_GCM)
                .setEncryptionPaddings(KeyProperties.ENCRYPTION_PADDING_NONE).build());
        return generator.generateKey();
    }

    static Credentials load(Context context) throws Exception {
        SharedPreferences preferences = prefs(context);
        String payload = preferences.getString("payload", null);
        if (payload == null) return null;
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.DECRYPT_MODE, key(false),
                new GCMParameterSpec(128, Base64.decode(preferences.getString("iv", ""), Base64.NO_WRAP)));
        JSONObject value = new JSONObject(new String(
                cipher.doFinal(Base64.decode(payload, Base64.NO_WRAP)), StandardCharsets.UTF_8));
        return new Credentials(value.getString("app_id"), value.getString("app_secret"), value.getString("base"));
    }

    void save(Context context) throws Exception {
        Cipher cipher = Cipher.getInstance("AES/GCM/NoPadding");
        cipher.init(Cipher.ENCRYPT_MODE, key(true));
        String value = new JSONObject().put("app_id", appId).put("app_secret", secret).put("base", base).toString();
        byte[] encrypted = cipher.doFinal(value.getBytes(StandardCharsets.UTF_8));
        if (!prefs(context).edit().putString("iv", Base64.encodeToString(cipher.getIV(), Base64.NO_WRAP))
                .putString("payload", Base64.encodeToString(encrypted, Base64.NO_WRAP)).commit()) {
            throw new IllegalStateException("凭据保存失败");
        }
    }

    static void clear(Context context) {
        prefs(context).edit().clear().apply();
    }
}
