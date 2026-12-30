package com.phonepc.remote;

import java.net.URL;
import java.util.Locale;
import java.util.regex.Pattern;

/**
 * Checks for values that arrive from outside the app: deep links and update URLs.
 * No Android classes here, so the rules can be tested on a plain JVM.
 */
final class LinkRules {

    // Same rules as the web client (web/app.js)
    private static final Pattern ID = Pattern.compile("\\d{9}");
    private static final Pattern PIN = Pattern.compile("\\d{4,8}");
    private static final Pattern HOST = Pattern.compile("[A-Za-z0-9.-]+(:\\d{1,5})?");

    private static final Pattern REPO_URL =
            Pattern.compile("https://github\\.com/TM-TOMATO/PhonePC-Remote/[A-Za-z0-9._/-]+");

    private LinkRules() {}

    static final class DeepLink {
        final String id;
        final String pin;
        final String host; // "" when the link does not name a PC
        final String proto;

        private DeepLink(String id, String pin, String host, String proto) {
            this.id = id;
            this.pin = pin;
            this.host = host;
            this.proto = proto;
        }
    }

    /** Returns null unless every value in the link is valid. */
    static DeepLink parseDeepLink(String scheme, String authority, String id, String pin, String host, String proto) {
        String linkScheme = (scheme == null) ? "" : scheme.toLowerCase(Locale.ROOT);
        boolean isWebLink = linkScheme.equals("http") || linkScheme.equals("https");
        if (!isWebLink && !linkScheme.equals("phonepc")) return null;

        String cleanId = (id == null) ? "" : id.replaceAll("\\s+", "");
        String cleanPin = (pin == null) ? "" : pin.trim();
        String cleanHost = (host == null) ? "" : host;
        String cleanProto = (proto == null) ? "" : proto;

        if (cleanHost.isEmpty() && isWebLink) cleanHost = (authority == null) ? "" : authority;
        if (cleanProto.isEmpty()) cleanProto = isWebLink ? linkScheme : "http";

        if (!ID.matcher(cleanId).matches() || !PIN.matcher(cleanPin).matches()) return null;
        if (!cleanHost.isEmpty() && !HOST.matcher(cleanHost).matches()) return null;
        if (!cleanProto.equals("http") && !cleanProto.equals("https")) return null;

        return new DeepLink(cleanId, cleanPin, cleanHost, cleanProto);
    }

    /** True only for pages and files of this project's own GitHub repository. */
    static boolean isProjectUrl(String url) {
        return url != null && REPO_URL.matcher(url).matches() && !url.contains("..");
    }

    /** GitHub sends release downloads on to its own file servers. Every hop has to stay there. */
    static boolean isTrustedDownloadHop(URL url) {
        String host = url.getHost().toLowerCase(Locale.ROOT);
        return "https".equalsIgnoreCase(url.getProtocol())
                && (url.getPort() == -1 || url.getPort() == 443)
                && url.getUserInfo() == null
                && (host.equals("github.com") || host.endsWith(".githubusercontent.com"));
    }
}
