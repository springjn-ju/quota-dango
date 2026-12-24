package local.credits.indicator;

import java.io.ByteArrayOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.URL;
import java.net.URLEncoder;
import java.nio.charset.StandardCharsets;
import java.util.HashSet;
import java.util.Set;
import javax.net.ssl.HttpsURLConnection;
import org.json.JSONArray;
import org.json.JSONObject;

final class FeishuQuota {
    static final String[] WINDOWS = {"5 小时", "每周"};
    private static final String HOST = "https://open.feishu.cn/open-apis";
    private static final int FIELD_NOT_FOUND = 1254045;
    private final Credentials credentials;
    private String tenantToken;
    private long tokenUntil;
    private String table;

    FeishuQuota(Credentials credentials) {
        this.credentials = credentials;
    }

    JSONArray load() throws Exception {
        if (tenantToken == null || android.os.SystemClock.elapsedRealtime() >= tokenUntil) {
            JSONObject grant = new JSONObject().put("app_id", credentials.appId)
                    .put("app_secret", credentials.secret);
            JSONObject response = request("/auth/v3/tenant_access_token/internal", grant, false);
            tenantToken = response.getString("tenant_access_token");
            tokenUntil = android.os.SystemClock.elapsedRealtime() + Math.max(0, response.optLong("expire") - 60) * 1000L;
        }
        String path = "/bitable/v1/apps/" + credentials.base + "/tables";
        if (table == null) {
            JSONArray tables = readPages(path, null);
            String current = null;
            for (int index = 0; index < tables.length(); index++) {
                JSONObject item = tables.getJSONObject(index);
                if (!"当前额度".equals(item.optString("name"))) continue;
                if (current != null) throw new IOException("存在多张「当前额度」表");
                current = item.getString("table_id");
            }
            if (current == null) throw new IOException("找不到「当前额度」表");
            if (!current.matches("[A-Za-z0-9]+")) throw new IOException("飞书返回的数据表标识无效");
            table = current;
        }
        JSONArray fields = new JSONArray().put("账户名称").put("额度池标识")
                .put("数据采集时间").put("最后成功同步时间").put("运行状态");
        for (String window : WINDOWS) {
            fields.put(window + "已使用（%）").put(window + "剩余（%）").put(window + "恢复时间");
        }
        fields.put(ResetCards.COUNT).put(ResetCards.EXPIRY).put(ResetCards.STATUS).put(ResetCards.DETAILS);
        String recordsPath = path + "/" + table + "/records/search";
        try {
            try {
                return readPages(recordsPath, new JSONObject().put("field_names", fields));
            } catch (ApiError failure) {
                if (failure.code != FIELD_NOT_FOUND) throw failure;
                // Older tables may only have some of the optional reset-card fields.
                return readPages(recordsPath, new JSONObject());
            }
        } catch (ApiError failure) {
            table = null;
            throw failure;
        }
    }

    private JSONArray readPages(String path, JSONObject body) throws Exception {
        JSONArray items = new JSONArray();
        Set<String> visited = new HashSet<>();
        String pageToken = "";
        do {
            String query = "?page_size=100";
            if (!pageToken.isEmpty()) query += "&page_token=" + URLEncoder.encode(pageToken, "UTF-8");
            JSONObject data = request(path + query, body, true).getJSONObject("data");
            JSONArray page = data.optJSONArray("items");
            if (page != null) {
                for (int index = 0; index < page.length(); index++) items.put(page.getJSONObject(index));
            }
            if (!data.optBoolean("has_more")) return items;
            pageToken = data.optString("page_token");
        } while (!pageToken.isEmpty() && visited.add(pageToken));
        throw new IOException("飞书分页响应不完整");
    }

    private JSONObject request(String path, JSONObject body, boolean authorized) throws Exception {
        HttpsURLConnection connection = (HttpsURLConnection) new URL(HOST + path).openConnection();
        try {
            connection.setConnectTimeout(10000);
            connection.setReadTimeout(10000);
            connection.setInstanceFollowRedirects(false);
            connection.setRequestProperty("Accept", "application/json");
            if (authorized) connection.setRequestProperty("Authorization", "Bearer " + tenantToken);
            if (body != null) {
                connection.setRequestMethod("POST");
                connection.setDoOutput(true);
                connection.setRequestProperty("Content-Type", "application/json; charset=utf-8");
                byte[] payload = body.toString().getBytes(StandardCharsets.UTF_8);
                connection.setFixedLengthStreamingMode(payload.length);
                try (OutputStream out = connection.getOutputStream()) { out.write(payload); }
            }
            int status = connection.getResponseCode();
            InputStream stream = status < 400 ? connection.getInputStream() : connection.getErrorStream();
            if (stream == null || status < 200 || (status >= 300 && status < 400)) throw new ApiError(status);
            JSONObject response;
            try (InputStream in = stream; ByteArrayOutputStream buffer = new ByteArrayOutputStream()) {
                byte[] chunk = new byte[4096];
                int count;
                while ((count = in.read(chunk)) != -1) {
                    if (buffer.size() + count > 2_000_000) throw new IOException("飞书响应过大");
                    buffer.write(chunk, 0, count);
                }
                response = new JSONObject(new String(buffer.toByteArray(), StandardCharsets.UTF_8));
            }
            int code = response.optInt("code", -1);
            if (status >= 400 || code != 0) {
                if (authorized && (status == 401 || code == 99991663 || code == 99991668)) tenantToken = null;
                throw new ApiError(code > 0 ? code : status);
            }
            return response;
        } finally {
            connection.disconnect();
        }
    }

    static final class ApiError extends IOException {
        final int code;

        ApiError(int code) {
            super("飞书请求失败（" + code + "）");
            this.code = code;
        }
    }

    static String text(JSONObject fields, String name) {
        Object value = fields.opt(name);
        if (value instanceof String) return ((String) value).trim();
        if (value instanceof JSONArray) {
            StringBuilder text = new StringBuilder();
            JSONArray segments = (JSONArray) value;
            for (int index = 0; index < segments.length(); index++) {
                JSONObject segment = segments.optJSONObject(index);
                if (segment != null) text.append(segment.optString("text"));
            }
            return text.toString().trim();
        }
        return "";
    }

    static Double remaining(JSONObject fields, String window) {
        Double remaining = percent(fields.opt(window + "剩余（%）"));
        if (remaining != null) return remaining;
        Double used = percent(fields.opt(window + "已使用（%）"));
        return used == null ? null : 100 - used;
    }

    private static Double percent(Object value) {
        if (!(value instanceof Number)) return null;
        double number = ((Number) value).doubleValue();
        return number >= 0 && number <= 100 ? number : null;
    }
}
