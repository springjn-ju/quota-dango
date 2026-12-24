package local.credits.indicator;

import java.util.ArrayList;
import java.util.List;
import org.json.JSONObject;

final class ResetCards {
    static final String COUNT = "重置卡可用张数";
    static final String EXPIRY = "重置卡明细最近到期";
    static final String STATUS = "重置卡数据状态";
    static final String DETAILS = "重置卡明细";

    final Long available;
    final String expiry;
    final String status;
    final List<Detail> details;
    final String collected;
    final boolean hasFields;

    ResetCards(JSONObject fields) {
        available = count(fields.opt(COUNT));
        expiry = FeishuQuota.text(fields, EXPIRY);
        status = FeishuQuota.text(fields, STATUS);
        details = parseDetails(FeishuQuota.text(fields, DETAILS));
        collected = FeishuQuota.text(fields, "数据采集时间");
        hasFields = available != null || !expiry.isEmpty() || !status.isEmpty() || !details.isEmpty();
    }

    boolean newerThan(ResetCards previous) {
        if (hasFields != previous.hasFields) return hasFields;
        // The producer writes Beijing time in a sortable format. Missing dates sort last.
        String date = collected.matches("\\d{4}-.*") ? collected : "";
        String oldDate = previous.collected.matches("\\d{4}-.*") ? previous.collected : "";
        return date.compareTo(oldDate) > 0;
    }

    static Long count(Object field) {
        if (!(field instanceof Number)) return null;
        double number = ((Number) field).doubleValue();
        return number >= 0 && number < Long.MAX_VALUE && number == Math.floor(number)
                ? ((Number) field).longValue() : null;
    }

    static List<Detail> parseDetails(String value) {
        List<Detail> details = new ArrayList<>();
        for (String raw : value.split("\\R")) {
            String line = raw.trim();
            if (line.isEmpty() || "不可用".equals(line) || "无可用卡".equals(line)) continue;
            String[] fields = line.split("｜", -1);
            if (fields.length == 4 && fields[2].startsWith("发放 ") && fields[3].startsWith("到期 ")) {
                details.add(new Detail(fields[0], fields[1], fields[2].substring(3), fields[3].substring(3)));
            } else {
                details.add(new Detail(line, "", "", ""));
            }
        }
        return details;
    }

    static final class Detail {
        final String title;
        final String status;
        final String granted;
        final String expires;

        Detail(String title, String status, String granted, String expires) {
            this.title = title;
            this.status = status;
            this.granted = granted;
            this.expires = expires;
        }
    }
}
