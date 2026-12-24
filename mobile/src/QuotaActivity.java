package local.credits.indicator;

import android.app.Activity;
import android.app.AlertDialog;
import android.graphics.Canvas;
import android.graphics.DashPathEffect;
import android.graphics.LinearGradient;
import android.graphics.Paint;
import android.graphics.Rect;
import android.graphics.Shader;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.text.InputType;
import android.view.Gravity;
import android.view.View;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.ImageView;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.TextView;
import java.io.IOException;
import java.time.Duration;
import java.time.LocalDateTime;
import java.time.ZoneId;
import java.time.ZonedDateTime;
import java.time.format.DateTimeFormatter;
import java.util.HashSet;
import java.util.LinkedHashMap;
import java.util.Locale;
import java.util.Map;
import java.util.Set;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;
import org.json.JSONArray;
import org.json.JSONObject;

public final class QuotaActivity extends Activity {
    private static final int BACKGROUND = 0xff101922;
    private static final int CARD = 0xff1c2b39;
    private static final int TEXT = 0xffeef4fa;
    private static final int MUTED = 0xffacbdcd;
    private static final int GREEN = 0xff55dfac;
    private static final ZoneId CHINA = ZoneId.of("Asia/Shanghai");
    private static final DateTimeFormatter FEISHU_TIME = DateTimeFormatter.ofPattern("uuuu-MM-dd HH:mm:ss");
    private static final DateTimeFormatter BEIJING_RESET = DateTimeFormatter.ofPattern("M 月 d 日 HH:mm", Locale.CHINA);
    private static final DateTimeFormatter BEIJING_RESET_WITH_YEAR =
            DateTimeFormatter.ofPattern("uuuu 年 M 月 d 日 HH:mm", Locale.CHINA);
    private static final int TICKET_TEXT = 0xffe1dbff;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final ExecutorService network = Executors.newSingleThreadExecutor();
    private final Runnable poll = this::refresh;
    private final Set<String> expandedResetCards = new HashSet<>();
    private LinearLayout sections;
    private TextView status;
    private Button refreshButton;
    private Credentials credentials;
    private FeishuQuota service;
    private JSONArray rows;
    private String credentialStatus = "请先配置飞书多维表格";
    private boolean foreground;
    private boolean loading;

    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        getWindow().setStatusBarColor(BACKGROUND);
        getWindow().setNavigationBarColor(BACKGROUND);
        getWindow().getDecorView().setSystemUiVisibility(0);

        ScrollView scroll = new ScrollView(this);
        scroll.setFillViewport(true);
        scroll.setBackgroundColor(BACKGROUND);
        LinearLayout root = column();
        root.setPadding(dp(20), dp(24), dp(20), dp(24));
        scroll.addView(root);
        scroll.setOnApplyWindowInsetsListener((view, insets) -> {
            view.setPadding(insets.getSystemWindowInsetLeft(), insets.getSystemWindowInsetTop(),
                    insets.getSystemWindowInsetRight(), insets.getSystemWindowInsetBottom());
            return insets;
        });
        setContentView(scroll);

        LinearLayout heading = row();
        ImageView icon = new ImageView(this);
        icon.setImageResource(getApplicationInfo().icon);
        icon.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams iconSize = new LinearLayout.LayoutParams(dp(48), dp(48));
        iconSize.rightMargin = dp(8);
        heading.addView(icon, iconSize);
        String appName = getApplicationInfo().loadLabel(getPackageManager()).toString();
        heading.addView(label(appName, 30, TEXT, true), new LinearLayout.LayoutParams(0, -2, 1));
        root.addView(heading);
        status = label("", 14, MUTED, false);
        status.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
        add(root, status, 7);

        LinearLayout actions = row();
        refreshButton = action("立即刷新", GREEN, this::refresh);
        actions.addView(refreshButton, new LinearLayout.LayoutParams(0, dp(48), 1));
        Button settings = action("飞书设置", TEXT, this::editSettings);
        LinearLayout.LayoutParams settingSize = new LinearLayout.LayoutParams(0, dp(48), 1);
        settingSize.leftMargin = dp(12);
        actions.addView(settings, settingSize);
        add(root, actions, 18);
        sections = column();
        add(root, sections, 20);

        try {
            setCredentials(Credentials.load(this));
        } catch (Exception failure) {
            setCredentials(null);
            credentialStatus = "无法读取本机凭据，请在飞书设置中重新保存";
        }
        status.setText(credentialStatus);
        render();
    }

    @Override protected void onResume() {
        super.onResume();
        foreground = true;
        refresh();
    }

    @Override protected void onPause() {
        foreground = false;
        handler.removeCallbacks(poll);
        super.onPause();
    }

    @Override protected void onDestroy() {
        handler.removeCallbacks(poll);
        network.shutdownNow();
        super.onDestroy();
    }

    private void setCredentials(Credentials value) {
        credentials = value;
        service = value == null ? null : new FeishuQuota(value);
        rows = null;
        expandedResetCards.clear();
        loading = false;
        refreshButton.setEnabled(value != null);
    }

    private void refresh() {
        if (!foreground || service == null || loading) return;
        handler.removeCallbacks(poll);
        loading = true;
        refreshButton.setEnabled(false);
        status.setText("正在读取飞书");
        FeishuQuota current = service;
        network.execute(() -> {
            try {
                JSONArray result = current.load();
                handler.post(() -> finishRefresh(current, result, null));
            } catch (Exception failure) {
                String message = failure instanceof FeishuQuota.ApiError ? failure.getMessage()
                        : failure instanceof IOException && failure.getMessage() != null
                                && failure.getMessage().matches("飞书.*|找不到.*|存在多张.*")
                                ? failure.getMessage() : "连接飞书失败，请检查网络和表格设置";
                handler.post(() -> finishRefresh(current, null, message));
            }
        });
    }

    private void finishRefresh(FeishuQuota current, JSONArray result, String error) {
        if (isDestroyed() || service != current) return;
        loading = false;
        refreshButton.setEnabled(true);
        if (result != null) {
            rows = result;
            status.setText(rows.length() == 0 ? "飞书「当前额度」暂无记录" : "已连接飞书多维表格");
        } else {
            status.setText(error + (rows == null || rows.length() == 0 ? "" : " · 保留上次读数"));
        }
        render();
        if (foreground) handler.postDelayed(poll, 60_000);
    }

    private void render() {
        sections.removeAllViews();
        if (rows == null || rows.length() == 0) {
            for (String window : FeishuQuota.WINDOWS) card(sections, window, null);
            return;
        }
        Map<String, ResetCards> resetByAccount = new LinkedHashMap<>();
        for (int index = 0; index < rows.length(); index++) {
            JSONObject record = rows.optJSONObject(index);
            JSONObject fields = record == null ? null : record.optJSONObject("fields");
            if (fields == null) continue;
            String account = FeishuQuota.text(fields, "账户名称");
            String pool = FeishuQuota.text(fields, "额度池标识");
            String heading = account.isEmpty() ? pool : account;
            if (rows.length() > 1 && !account.isEmpty() && !pool.isEmpty()) heading += " · " + pool;
            if (!heading.isEmpty()) add(sections, label(heading, 14, MUTED, true), index == 0 ? 0 : 22);
            for (String window : FeishuQuota.WINDOWS) card(sections, window, fields);
            String collected = FeishuQuota.text(fields, "数据采集时间");
            String synced = FeishuQuota.text(fields, "最后成功同步时间");
            String state = FeishuQuota.text(fields, "运行状态");
            String footer = collected.isEmpty() ? "采集时间未知" : "采集时间  " + collected;
            if (!synced.isEmpty()) footer += "\n飞书同步  " + synced;
            if (!state.isEmpty() && !"正常".equals(state)) footer += "\n" + state;
            ZonedDateTime sampled = date(collected);
            if (sampled != null && Duration.between(sampled, ZonedDateTime.now(CHINA)).toMinutes() >= 15) {
                footer += "\n额度数据超过 15 分钟未更新";
            }
            TextView detail = label(footer, 13, MUTED, false);
            detail.setLineSpacing(dp(4), 1f);
            add(sections, detail, 14);
            ResetCards previous = resetByAccount.get(account);
            ResetCards cards = new ResetCards(fields);
            if (previous == null || cards.newerThan(previous)) resetByAccount.put(account, cards);
        }
        for (Map.Entry<String, ResetCards> entry : resetByAccount.entrySet()) {
            resetTicket(entry.getKey(), entry.getValue(), resetByAccount.size() > 1);
        }
    }

    private void resetTicket(String account, ResetCards cards, boolean showAccount) {
        if (showAccount && !account.isEmpty()) add(sections, label(account, 14, MUTED, true), 18);
        boolean hasAvailable = cards.available != null && cards.available > 0;
        boolean hasExpiry = date(cards.expiry) != null;
        LinearLayout ticket = row();
        GradientDrawable paper = new GradientDrawable(GradientDrawable.Orientation.TL_BR, hasAvailable
                ? new int[] {0xff242852, 0xff34325f, 0xff262c51} : new int[] {0xff212b3a, 0xff263044});
        paper.setCornerRadius(dp(17));
        paper.setStroke(dp(1), hasAvailable ? 0xff4b4b75 : 0xff38475a);
        ticket.setBackground(paper);
        LinearLayout body = column();
        body.setPadding(dp(14), dp(13), dp(6), dp(13));
        ticket.addView(body, new LinearLayout.LayoutParams(0, -2, 1));
        LinearLayout title = row();
        TextView symbol = label("↻", 19, TICKET_TEXT, true);
        symbol.setGravity(Gravity.CENTER);
        symbol.setBackground(surface(0xff474377, 8));
        symbol.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        LinearLayout.LayoutParams symbolSize = new LinearLayout.LayoutParams(dp(26), dp(26));
        symbolSize.rightMargin = dp(8);
        title.addView(symbol, symbolSize);
        title.addView(label("额度重置卡", 17, TEXT, true),
                new LinearLayout.LayoutParams(0, -2, 1));
        body.addView(title);

        String message;
        if (hasExpiry) {
            message = "明细中最早到期";
        } else if (cards.available != null && cards.available == 0) {
            message = "当前无可用重置卡";
        } else if ("明细中的可用卡无到期时间".equals(cards.expiry)) {
            message = "明细中的可用卡无到期时间";
        } else if (cards.available == null) {
            message = "暂无可用张数";
        } else {
            message = "到期时间暂无";
        }
        add(body, label(message, 12, TICKET_TEXT, false), 7);
        if (hasExpiry) add(body, label("北京时间 " + cardTime(cards.expiry), 13, TEXT, true), 2);
        if ("明细不完整".equals(cards.status) || "仅返回张数".equals(cards.status)) {
            add(body, label(cards.status, 12, TICKET_TEXT, false), 4);
        }

        ticket.addView(ticketSeam(), new LinearLayout.LayoutParams(dp(12), -1));
        LinearLayout stub = column();
        stub.setPadding(dp(3), dp(9), dp(8), dp(9));
        stub.setGravity(Gravity.CENTER);
        ticket.addView(stub, new LinearLayout.LayoutParams(dp(72), -2));
        String count = cards.available == null ? "—" : cards.available.toString();
        TextView countView = label(count, count.length() <= 3 ? 30 : 19, TICKET_TEXT, true);
        countView.setGravity(Gravity.CENTER);
        stub.addView(countView);
        TextView unit = label(cards.available == null ? "张数未知" : "张可用", 12, TICKET_TEXT, false);
        unit.setGravity(Gravity.CENTER);
        stub.addView(unit);
        add(sections, ticket, 15);
        if (!cards.details.isEmpty()) resetDetails(account, cards);
    }

    private View ticketSeam() {
        return new View(this) {
            private final Paint line = new Paint(Paint.ANTI_ALIAS_FLAG);
            private final Paint cutout = new Paint(Paint.ANTI_ALIAS_FLAG);
            {
                line.setColor(0xff807caa);
                line.setStrokeWidth(dp(1));
                line.setPathEffect(new DashPathEffect(new float[] {dp(3), dp(4)}, 0));
                setLayerType(View.LAYER_TYPE_SOFTWARE, null);
                cutout.setColor(BACKGROUND);
                setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
            }

            @Override protected void onDraw(Canvas canvas) {
                float center = getWidth() / 2f;
                canvas.drawLine(center, 0, center, getHeight(), line);
                canvas.drawCircle(center, 0, center, cutout);
                canvas.drawCircle(center, getHeight(), center, cutout);
            }
        };
    }

    private void resetDetails(String account, ResetCards cards) {
        LinearLayout list = column();
        for (ResetCards.Detail detail : cards.details) {
            LinearLayout item = column();
            item.setPadding(dp(12), dp(9), dp(12), dp(9));
            item.setBackground(surface(CARD, 11));
            LinearLayout heading = row();
            heading.addView(label(detail.title, 14, TEXT, true), new LinearLayout.LayoutParams(0, -2, 1));
            if (!detail.status.isEmpty()) {
                heading.addView(label(detail.status, 12, "可用".equals(detail.status) ? GREEN : MUTED, false));
            }
            item.addView(heading);
            if (!detail.granted.isEmpty()) add(item, label("发放 · " + detailTime(detail.granted), 13, MUTED, false), 4);
            if (!detail.expires.isEmpty()) add(item, label("到期 · " + detailTime(detail.expires), 13, MUTED, false), 3);
            add(list, item, 7);
        }
        boolean expanded = expandedResetCards.contains(account);
        list.setVisibility(expanded ? View.VISIBLE : View.GONE);
        Button toggle = action(expanded ? "收起卡片明细" : "查看卡片明细", TICKET_TEXT, () -> {});
        toggle.setGravity(Gravity.CENTER_VERTICAL | Gravity.START);
        toggle.setPadding(dp(13), 0, dp(13), 0);
        toggle.setOnClickListener(view -> {
            boolean open = list.getVisibility() != View.VISIBLE;
            if (open) expandedResetCards.add(account);
            else expandedResetCards.remove(account);
            toggle.setText(open ? "收起卡片明细" : "查看卡片明细");
            list.setVisibility(open ? View.VISIBLE : View.GONE);
            if (open) list.post(() -> {
                View first = list.getChildAt(0);
                first.requestRectangleOnScreen(new Rect(0, 0, first.getWidth(), first.getHeight()), false);
            });
        });
        LinearLayout.LayoutParams toggleSize = new LinearLayout.LayoutParams(-1, dp(48));
        toggleSize.topMargin = dp(8);
        sections.addView(toggle, toggleSize);
        sections.addView(list);
    }

    private static String cardTime(String value) {
        ZonedDateTime timestamp = date(value);
        if (timestamp == null) return value;
        DateTimeFormatter format = timestamp.getYear() == ZonedDateTime.now(CHINA).getYear()
                ? BEIJING_RESET : BEIJING_RESET_WITH_YEAR;
        return format.format(timestamp);
    }

    private static String detailTime(String value) {
        return date(value) == null ? value : "北京时间 " + cardTime(value);
    }

    private void card(LinearLayout parent, String window, JSONObject fields) {
        LinearLayout card = column();
        card.setPadding(dp(16), dp(15), dp(16), dp(15));
        card.setBackground(surface(CARD, 19));
        LinearLayout headline = row();
        Double remaining = fields == null ? null : FeishuQuota.remaining(fields, window);
        Heat heat = Heat.forRemaining(remaining);
        TextView name = label(window + "剩余额度", 17, TEXT, true);
        headline.addView(name, new LinearLayout.LayoutParams(0, -2, 1));
        TextView percent = label(remaining == null ? "—" : percentage(remaining), 26, heat.color, true);
        percent.setGravity(Gravity.END);
        headline.addView(percent);
        if (remaining != null) {
            LinearLayout.LayoutParams heatSize = new LinearLayout.LayoutParams(-2, -2);
            heatSize.leftMargin = dp(6);
            headline.addView(label(heat.label, 12, heat.color, true), heatSize);
        }
        card.addView(headline);

        HeatMeter meter = new HeatMeter(remaining == null ? 0 : remaining, heat);
        LinearLayout.LayoutParams meterSize = new LinearLayout.LayoutParams(-1, dp(10));
        meterSize.topMargin = dp(9);
        card.addView(meter, meterSize);

        String resetText = fields == null ? "" : FeishuQuota.text(fields, window + "恢复时间");
        ZonedDateTime reset = date(resetText);
        String countdown = reset != null ? resetCountdown(reset, ZonedDateTime.now(CHINA))
                : resetText.isEmpty() || "不可用".equals(resetText) ? "恢复时间暂无" : resetText;
        add(card, label(countdown, 13, MUTED, false), 10);
        if (reset != null) {
            TextView absolute = label("北京时间 " + BEIJING_RESET.format(reset) + " 恢复", 13, MUTED, false);
            add(card, absolute, 5);
        }
        add(parent, card, 12);
    }

    private enum Heat {
        UNKNOWN("", MUTED, MUTED),
        COOL("充足", 0xff86dfc9, 0xff59a9fa),
        WARM("留意", 0xffffd16b, 0xffa0d88e),
        HOT("紧张", 0xffffad73, 0xffffd16b),
        CRITICAL("即将用尽", 0xffff858b, 0xffffa060),
        EXHAUSTED("已用尽", 0xffff858b, 0xffff858b);

        final String label;
        final int color;
        final int meterStart;

        Heat(String label, int color, int meterStart) {
            this.label = label;
            this.color = color;
            this.meterStart = meterStart;
        }

        static Heat forRemaining(Double remaining) {
            if (remaining == null) return UNKNOWN;
            if (remaining <= 0) return EXHAUSTED;
            if (remaining <= 5) return CRITICAL;
            if (remaining <= 20) return HOT;
            if (remaining <= 40) return WARM;
            return COOL;
        }
    }

    private final class HeatMeter extends View {
        private final Paint track = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint fill = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final float fraction;
        private final Heat heat;

        HeatMeter(double remaining, Heat heat) {
            super(QuotaActivity.this);
            fraction = (float) (remaining / 100);
            this.heat = heat;
            track.setColor(0xff405365);
            setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        }

        @Override protected void onSizeChanged(int width, int height, int oldWidth, int oldHeight) {
            super.onSizeChanged(width, height, oldWidth, oldHeight);
            if (width <= 0 || fraction <= 0) return;
            fill.setShader(new LinearGradient(0, 0, width * fraction, 0,
                    heat.meterStart, heat.color, Shader.TileMode.CLAMP));
        }

        @Override protected void onDraw(Canvas canvas) {
            float width = getWidth();
            float height = getHeight();
            float radius = height / 2;
            canvas.drawRoundRect(0, 0, width, height, radius, radius, track);
            if (fraction > 0) {
                canvas.drawRoundRect(0, 0, width * fraction, height, radius, radius, fill);
            }
        }
    }

    private static String percentage(double value) {
        return String.format(Locale.CHINA, value == Math.rint(value) ? "%.0f%%" : "%.1f%%", value);
    }

    private static ZonedDateTime date(String value) {
        try { return LocalDateTime.parse(value, FEISHU_TIME).atZone(CHINA); }
        catch (java.time.format.DateTimeParseException ignored) { return null; }
    }

    private static String resetCountdown(ZonedDateTime reset, ZonedDateTime now) {
        Duration remaining = Duration.between(now, reset);
        if (remaining.isNegative() || remaining.isZero()) return "已到恢复时间，等待新读数";
        long minutes = remaining.toMinutes();
        if (!remaining.minusMinutes(minutes).isZero()) minutes++;
        String countdown = minutes >= 1440 ? minutes / 1440 + " 天 " + minutes % 1440 / 60 + " 小时"
                : minutes >= 60 ? minutes / 60 + " 小时 " + minutes % 60 + " 分钟" : minutes + " 分钟";
        return countdown + "后恢复";
    }

    private void editSettings() {
        LinearLayout form = column();
        form.setPadding(dp(22), dp(8), dp(22), dp(4));
        EditText appId = field("App ID", credentials == null ? "" : credentials.appId, false);
        EditText secret = field(credentials == null ? "App Secret" : "App Secret（留空沿用）", "", true);
        EditText base = field("多维表格 Base 链接或 token", credentials == null ? "" : credentials.base, false);
        form.addView(appId);
        form.addView(secret);
        form.addView(base);
        ScrollView scroll = new ScrollView(this);
        scroll.addView(form);
        AlertDialog dialog = new AlertDialog.Builder(this).setTitle("飞书设置")
                .setView(scroll).setPositiveButton("保存并同步", null)
                .setNegativeButton("取消", null)
                .setNeutralButton(credentials == null ? null : "清除配置", (d, which) -> {
                    Credentials.clear(this);
                    setCredentials(null);
                    handler.removeCallbacks(poll);
                    status.setText("请先配置飞书多维表格");
                    render();
                }).create();
        dialog.getWindow().addFlags(WindowManager.LayoutParams.FLAG_SECURE);
        dialog.show();
        dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(view -> {
            String app = appId.getText().toString().trim();
            String password = secret.getText().toString().trim();
            if (password.isEmpty() && credentials != null && app.equals(credentials.appId)) {
                password = credentials.secret;
            }
            try {
                Credentials updated = new Credentials(app, password, base.getText().toString());
                updated.save(this);
                setCredentials(updated);
                render();
                dialog.dismiss();
                refresh();
            } catch (IllegalArgumentException failure) {
                base.setError(failure.getMessage());
            } catch (Exception failure) {
                base.setError("无法保存本机凭据");
            }
        });
    }

    private EditText field(String hint, String value, boolean secret) {
        EditText field = new EditText(this);
        field.setHint(hint);
        field.setText(value);
        field.setSingleLine(true);
        field.setInputType(InputType.TYPE_CLASS_TEXT | (secret ? InputType.TYPE_TEXT_VARIATION_PASSWORD
                : InputType.TYPE_TEXT_VARIATION_URI));
        field.setImportantForAutofill(View.IMPORTANT_FOR_AUTOFILL_NO);
        return field;
    }

    private LinearLayout row() {
        LinearLayout layout = new LinearLayout(this);
        layout.setGravity(Gravity.CENTER_VERTICAL);
        return layout;
    }

    private LinearLayout column() {
        LinearLayout layout = new LinearLayout(this);
        layout.setOrientation(LinearLayout.VERTICAL);
        return layout;
    }

    private TextView label(String value, int size, int color, boolean bold) {
        TextView label = new TextView(this);
        label.setText(value);
        label.setTextSize(size);
        label.setTextColor(color);
        if (bold) label.setTypeface(Typeface.create("sans-serif-medium", Typeface.NORMAL));
        return label;
    }

    private Button action(String title, int color, Runnable run) {
        Button button = new Button(this);
        button.setText(title);
        button.setTextColor(color);
        button.setTextSize(14);
        button.setBackground(surface(CARD, 14));
        button.setOnClickListener(view -> run.run());
        return button;
    }

    private GradientDrawable surface(int color, int radius) {
        GradientDrawable shape = new GradientDrawable();
        shape.setColor(color);
        shape.setCornerRadius(dp(radius));
        return shape;
    }

    private void add(LinearLayout parent, View child, int top) {
        LinearLayout.LayoutParams size = new LinearLayout.LayoutParams(-1, -2);
        size.topMargin = dp(top);
        parent.addView(child, size);
    }

    private int dp(float value) {
        return Math.round(value * getResources().getDisplayMetrics().density);
    }
}
