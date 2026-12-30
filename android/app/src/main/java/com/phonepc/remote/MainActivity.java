package com.phonepc.remote;

import android.Manifest;
import android.annotation.SuppressLint;
import android.app.Activity;
import android.content.Intent;
import android.content.pm.ActivityInfo;
import android.content.pm.PackageInfo;
import android.content.pm.PackageManager;
import android.content.pm.Signature;
import android.content.pm.SigningInfo;
import android.net.Uri;
import android.os.Build;
import android.os.Bundle;
import android.os.VibrationEffect;
import android.os.Vibrator;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.webkit.DownloadListener;
import android.webkit.JavascriptInterface;
import android.webkit.PermissionRequest;
import android.webkit.ValueCallback;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.Toast;

import org.json.JSONObject;

import java.io.File;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.util.Arrays;
import java.util.HashSet;
import java.util.concurrent.atomic.AtomicBoolean;

public class MainActivity extends Activity {

    private static final int PERMISSION_REQUEST_CODE = 1001;
    private static final int FILE_CHOOSER_REQUEST_CODE = 1002;
    private static final int UNKNOWN_SOURCES_REQUEST_CODE = 1003;

    // Saved PCs live in the localStorage of this file:// origin. Another origin would start out empty.
    private static final String BUNDLED_WEB_ROOT = "file:///android_asset/web/";
    private static final int MAX_REDIRECTS = 5;

    private WebView mWebView;
    private ValueCallback<Uri[]> mFilePathCallback;
    private Vibrator mVibrator;
    private PermissionRequest mPendingPermissionRequest;
    private File mPendingInstallFile;
    private final AtomicBoolean mDownloading = new AtomicBoolean(false);

    @SuppressLint({"SetJavaScriptEnabled", "JavascriptInterface"})
    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);

        // Keep screen on while remote control is active
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        mVibrator = (Vibrator) getSystemService(VIBRATOR_SERVICE);

        mWebView = new WebView(this);
        setContentView(mWebView);

        configureWebView();

        // Check & request camera permission on app startup
        checkAndRequestPermissions();

        // Load bundled web app from assets (with deep link query parameters if launched via camera/QR/intent)
        boolean restored = savedInstanceState != null
                || (getIntent().getFlags() & Intent.FLAG_ACTIVITY_LAUNCHED_FROM_HISTORY) != 0;
        mWebView.loadUrl(resolveInitialUrl(getIntent(), restored));
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIncomingIntent(intent);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (mWebView != null) {
            mWebView.onResume();
            mWebView.resumeTimers();
            mWebView.evaluateJavascript("if (typeof window.handleAppResume === 'function') { window.handleAppResume(); }", null);
        }
        if (getRequestedOrientation() == ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE) {
            hideSystemUI();
        }
    }

    @Override
    protected void onPause() {
        super.onPause();
        if (mWebView != null) {
            mWebView.onPause();
        }
    }

    @Override
    protected void onDestroy() {
        if (mWebView != null) {
            mWebView.destroy();
            mWebView = null;
        }
        super.onDestroy();
    }

    private LinkRules.DeepLink readDeepLink(Intent intent) {
        if (intent == null || intent.getData() == null) {
            return null;
        }
        try {
            Uri uri = intent.getData();
            return LinkRules.parseDeepLink(
                    uri.getScheme(),
                    uri.getAuthority(),
                    uri.getQueryParameter("id"),
                    uri.getQueryParameter("pin"),
                    uri.getQueryParameter("host"),
                    uri.getQueryParameter("proto"));
        } catch (Exception e) {
            // Links without "//" have no query parameters to read
            return null;
        }
    }

    private String resolveInitialUrl(Intent intent, boolean restored) {
        String baseUrl = BUNDLED_WEB_ROOT + "index.html";
        LinkRules.DeepLink link = readDeepLink(intent);
        if (link == null) {
            return baseUrl;
        }

        StringBuilder sb = new StringBuilder(baseUrl);
        sb.append("?id=").append(Uri.encode(link.id));
        sb.append("&pin=").append(Uri.encode(link.pin));
        if (!link.host.isEmpty()) {
            sb.append("&host=").append(Uri.encode(link.host));
        }
        sb.append("&proto=").append(Uri.encode(link.proto));
        if (restored) {
            // The link may be hours old by now, so the page prefers a saved PC over it
            sb.append("&restored=1");
        }
        return sb.toString();
    }

    private void handleIncomingIntent(final Intent intent) {
        LinkRules.DeepLink link = readDeepLink(intent);
        if (link == null || mWebView == null) {
            return;
        }

        String js = "typeof window.handleDeepLinkConnect === 'function' && (window.handleDeepLinkConnect("
                + JSONObject.quote(link.id) + ", "
                + JSONObject.quote(link.pin) + ", "
                + JSONObject.quote(link.host) + ", "
                + JSONObject.quote(link.proto) + "), true)";
        mWebView.evaluateJavascript(js, result -> {
            // The page is still loading or its handler failed: open it with the link in the URL.
            // The return value is ignored, because "no" at the question about a new PC must not ask again.
            if (!"true".equals(result) && mWebView != null) {
                mWebView.loadUrl(resolveInitialUrl(intent, false));
            }
        });
    }

    private void runJs(String js) {
        if (mWebView != null) {
            mWebView.evaluateJavascript(js, null);
        }
    }

    private void toast(final String message) {
        runOnUiThread(() -> Toast.makeText(MainActivity.this, message, Toast.LENGTH_LONG).show());
    }

    private void openExternal(final String url) {
        runOnUiThread(() -> {
            try {
                startActivity(new Intent(Intent.ACTION_VIEW, Uri.parse(url)));
            } catch (Exception e) {
                Toast.makeText(MainActivity.this, "링크를 열 수 없습니다.", Toast.LENGTH_SHORT).show();
            }
        });
    }

    private void checkAndRequestPermissions() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
            java.util.List<String> needed = new java.util.ArrayList<>();
            if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                needed.add(Manifest.permission.CAMERA);
            }
            if (!needed.isEmpty()) {
                requestPermissions(needed.toArray(new String[0]), PERMISSION_REQUEST_CODE);
            }
        }
    }

    @SuppressLint("SetJavaScriptEnabled")
    private void configureWebView() {
        WebSettings settings = mWebView.getSettings();

        // Enable hardware acceleration
        mWebView.setLayerType(View.LAYER_TYPE_HARDWARE, null);

        // Essential WebSettings
        settings.setJavaScriptEnabled(true);
        settings.setDomStorageEnabled(true);
        settings.setDatabaseEnabled(true);
        // file:///android_asset still loads without these
        settings.setAllowFileAccess(false);
        settings.setAllowContentAccess(true);
        settings.setAllowFileAccessFromFileURLs(false);
        settings.setAllowUniversalAccessFromFileURLs(false);
        settings.setMediaPlaybackRequiresUserGesture(false);

        // Zoom settings
        settings.setSupportZoom(true);
        settings.setBuiltInZoomControls(false);
        settings.setDisplayZoomControls(false);

        // Cache settings
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.LOLLIPOP) {
            settings.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        }

        // Add native JavaScript bridge
        mWebView.addJavascriptInterface(new WebAppInterface(), "AndroidBridge");

        // Only the bundled page may run in here, because every page in this WebView can call AndroidBridge
        mWebView.setDownloadListener(new DownloadListener() {
            @Override
            public void onDownloadStart(String url, String userAgent, String contentDisposition, String mimetype, long contentLength) {
                openExternal(url);
            }
        });

        mWebView.setWebViewClient(new WebViewClient() {
            @Override
            public boolean shouldOverrideUrlLoading(WebView view, String url) {
                if (url.startsWith(BUNDLED_WEB_ROOT)) {
                    return false;
                }
                if (url.startsWith("http://") || url.startsWith("https://")) {
                    openExternal(url);
                }
                return true;
            }
        });

        mWebView.setWebChromeClient(new WebChromeClient() {
            // Handle WebRTC camera permission request from webview
            @Override
            public void onPermissionRequest(final PermissionRequest request) {
                runOnUiThread(() -> {
                    if (!isCameraRequestFromBundledPage(request)) {
                        request.deny();
                        return;
                    }
                    if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                        if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                            mPendingPermissionRequest = request;
                            requestPermissions(new String[]{Manifest.permission.CAMERA}, PERMISSION_REQUEST_CODE);
                            return;
                        }
                    }
                    request.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                });
            }

            @Override
            public void onPermissionRequestCanceled(PermissionRequest request) {
                super.onPermissionRequestCanceled(request);
                if (mPendingPermissionRequest == request) {
                    mPendingPermissionRequest = null;
                }
            }

            // Support camera file upload via <input type="file" accept="image/*" capture="environment">
            @Override
            public boolean onShowFileChooser(WebView webView, ValueCallback<Uri[]> filePathCallback, FileChooserParams fileChooserParams) {
                if (mFilePathCallback != null) {
                    mFilePathCallback.onReceiveValue(null);
                }
                mFilePathCallback = filePathCallback;

                Intent intent = fileChooserParams.createIntent();
                try {
                    startActivityForResult(intent, FILE_CHOOSER_REQUEST_CODE);
                } catch (Exception e) {
                    mFilePathCallback = null;
                    return false;
                }
                return true;
            }
        });
    }

    private boolean isCameraRequestFromBundledPage(PermissionRequest request) {
        String pageUrl = (mWebView != null) ? mWebView.getUrl() : null;
        return pageUrl != null && pageUrl.startsWith(BUNDLED_WEB_ROOT)
                && "file".equals(request.getOrigin().getScheme())
                && Arrays.asList(request.getResources()).contains(PermissionRequest.RESOURCE_VIDEO_CAPTURE);
    }

    @Override
    protected void onActivityResult(int requestCode, int resultCode, Intent data) {
        super.onActivityResult(requestCode, resultCode, data);
        if (requestCode == FILE_CHOOSER_REQUEST_CODE) {
            if (mFilePathCallback == null) return;
            mFilePathCallback.onReceiveValue(WebChromeClient.FileChooserParams.parseResult(resultCode, data));
            mFilePathCallback = null;
        } else if (requestCode == UNKNOWN_SOURCES_REQUEST_CODE) {
            File apkFile = mPendingInstallFile;
            mPendingInstallFile = null;
            if (apkFile == null || !apkFile.exists()) return;
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O && getPackageManager().canRequestPackageInstalls()) {
                promptInstallApk(apkFile);
            } else {
                toast("'이 출처의 앱 허용'이 꺼져 있어 설치하지 못했습니다. 업데이트를 다시 눌러주세요.");
            }
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == PERMISSION_REQUEST_CODE) {
            // A cancelled or overlapping request arrives with empty arrays, so ask the system instead
            boolean cameraGranted = Build.VERSION.SDK_INT < Build.VERSION_CODES.M
                    || checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED;

            if (mPendingPermissionRequest != null) {
                if (cameraGranted) {
                    mPendingPermissionRequest.grant(new String[]{PermissionRequest.RESOURCE_VIDEO_CAPTURE});
                } else {
                    mPendingPermissionRequest.deny();
                }
                mPendingPermissionRequest = null;
            }

            if (cameraGranted) {
                runJs("if (window.onCameraPermissionGranted) { window.onCameraPermissionGranted(); }");
            } else {
                runJs("if (window.onCameraPermissionDenied) { window.onCameraPermissionDenied(); }");
            }
        }
    }

    @Override
    public void onBackPressed() {
        if (mWebView == null) {
            super.onBackPressed();
            return;
        }
        mWebView.evaluateJavascript("typeof window.handleNativeBack === 'function' && window.handleNativeBack() === true", result -> {
            if (!"true".equals(result) && mWebView != null) {
                super.onBackPressed();
            }
        });
    }

    /**
     * Download an APK from this project's GitHub releases and trigger system installation
     */
    public void downloadAndInstallApk(final String downloadUrl) {
        if (!LinkRules.isProjectUrl(downloadUrl)) {
            toast("공식 배포 주소(GitHub)가 아니어서 다운로드하지 않습니다.");
            return;
        }
        if (!downloadUrl.endsWith(".apk")) {
            openExternal(downloadUrl);
            return;
        }
        if (!mDownloading.compareAndSet(false, true)) {
            toast("이미 다운로드 중입니다. 잠시만 기다려주세요.");
            return;
        }

        toast("📥 최신 앱 다운로드 중... 잠시만 기다려주세요.");

        new Thread(() -> {
            HttpURLConnection conn = null;
            File partFile = new File(getCacheDir(), "update.apk.part");
            File apkFile = new File(getCacheDir(), "update.apk");
            try {
                conn = openTrustedConnection(downloadUrl);
                long expected = conn.getContentLengthLong();
                long received = 0;
                try (InputStream in = conn.getInputStream(); FileOutputStream out = new FileOutputStream(partFile)) {
                    byte[] buffer = new byte[8192];
                    int len;
                    while ((len = in.read(buffer)) != -1) {
                        out.write(buffer, 0, len);
                        received += len;
                    }
                }
                if (expected >= 0 && received != expected) {
                    throw new IOException("다운로드가 중간에 끊겼습니다.");
                }
                if (!partFile.renameTo(apkFile)) {
                    throw new IOException("파일을 저장하지 못했습니다.");
                }
                verifyUpdateApk(apkFile);

                runOnUiThread(() -> {
                    Toast.makeText(MainActivity.this, "✅ 다운로드 완료! 설치 화면을 엽니다.", Toast.LENGTH_SHORT).show();
                    promptInstallApk(apkFile);
                });
            } catch (final Exception e) {
                partFile.delete();
                apkFile.delete();
                toast("업데이트 중단: " + e.getMessage());
            } finally {
                if (conn != null) conn.disconnect();
                mDownloading.set(false);
            }
        }).start();
    }

    private static HttpURLConnection openTrustedConnection(String address) throws IOException {
        URL url = new URL(address);
        for (int hop = 0; hop <= MAX_REDIRECTS; hop++) {
            if (!LinkRules.isTrustedDownloadHop(url)) {
                throw new IOException("허용되지 않은 주소입니다. (" + url.getHost() + ")");
            }
            HttpURLConnection conn = (HttpURLConnection) url.openConnection();
            conn.setConnectTimeout(15000);
            conn.setReadTimeout(60000);
            // Followed by hand below, so that every hop is checked
            conn.setInstanceFollowRedirects(false);
            conn.setRequestProperty("User-Agent", "PhonePC-Remote-Android");
            // Automatic gzip would hide the real Content-Length
            conn.setRequestProperty("Accept-Encoding", "identity");

            int status = conn.getResponseCode();
            if (status == HttpURLConnection.HTTP_OK) {
                return conn;
            }
            String location = conn.getHeaderField("Location");
            conn.disconnect();
            boolean isRedirect = status == HttpURLConnection.HTTP_MOVED_PERM
                    || status == HttpURLConnection.HTTP_MOVED_TEMP
                    || status == HttpURLConnection.HTTP_SEE_OTHER
                    || status == 307
                    || status == 308;
            if (!isRedirect || location == null) {
                throw new IOException("HTTP 응답 코드: " + status);
            }
            url = new URL(url, location);
        }
        throw new IOException("주소 이동이 너무 많습니다.");
    }

    /** Throws unless the file is a newer version of this app, signed by the same developer. */
    @SuppressWarnings("deprecation")
    private void verifyUpdateApk(File apkFile) throws Exception {
        PackageManager pm = getPackageManager();
        int flags = PackageManager.GET_SIGNATURES;
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P) {
            // Android 9 reads the certificates of an APK file only when GET_SIGNATURES is set as well
            flags |= PackageManager.GET_SIGNING_CERTIFICATES;
        }
        PackageInfo update = pm.getPackageArchiveInfo(apkFile.getPath(), flags);
        PackageInfo installed = pm.getPackageInfo(getPackageName(), flags);
        if (update == null || !getPackageName().equals(update.packageName) || !isSameSigner(installed, update)) {
            throw new IOException("신뢰할 수 없는 설치 파일입니다.");
        }
        if (update.versionCode <= installed.versionCode) {
            throw new IOException("이미 최신 버전입니다.");
        }
    }

    @SuppressWarnings("deprecation")
    private static boolean isSameSigner(PackageInfo installed, PackageInfo update) {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.P && installed.signingInfo != null && update.signingInfo != null) {
            Signature[] current = installed.signingInfo.getApkContentsSigners();
            SigningInfo next = update.signingInfo;
            // The history includes older keys, so an update with a properly rotated key still passes
            return next.hasMultipleSigners()
                    ? isSameSet(current, next.getApkContentsSigners())
                    : current != null && current.length == 1 && next.getSigningCertificateHistory() != null
                            && Arrays.asList(next.getSigningCertificateHistory()).contains(current[0]);
        }
        return isSameSet(installed.signatures, update.signatures);
    }

    private static boolean isSameSet(Signature[] a, Signature[] b) {
        return a != null && b != null && a.length > 0
                && new HashSet<>(Arrays.asList(a)).equals(new HashSet<>(Arrays.asList(b)));
    }

    private void promptInstallApk(File apkFile) {
        try {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                if (!getPackageManager().canRequestPackageInstalls()) {
                    mPendingInstallFile = apkFile;
                    Intent settingsIntent = new Intent(android.provider.Settings.ACTION_MANAGE_UNKNOWN_APP_SOURCES);
                    settingsIntent.setData(Uri.parse("package:" + getPackageName()));
                    startActivityForResult(settingsIntent, UNKNOWN_SOURCES_REQUEST_CODE);
                    Toast.makeText(this, "업데이트 설치를 위해 '이 출처의 앱 허용'을 활성화해주세요.", Toast.LENGTH_LONG).show();
                    return;
                }
            }

            Uri apkUri = Uri.parse("content://com.phonepc.remote.fileprovider/" + apkFile.getName());
            Intent installIntent = new Intent(Intent.ACTION_VIEW);
            installIntent.setDataAndType(apkUri, "application/vnd.android.package-archive");
            installIntent.addFlags(Intent.FLAG_GRANT_READ_URI_PERMISSION);
            installIntent.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
            startActivity(installIntent);
        } catch (Exception e) {
            Toast.makeText(this, "설치 화면 호출 실패: " + e.getMessage(), Toast.LENGTH_LONG).show();
        }
    }

    /**
     * Native JavaScript Interface exposed to web JS as window.AndroidBridge
     */
    public class WebAppInterface {

        @JavascriptInterface
        public void requestCameraPermission() {
            runOnUiThread(() -> {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                    if (checkSelfPermission(Manifest.permission.CAMERA) != PackageManager.PERMISSION_GRANTED) {
                        requestPermissions(new String[]{Manifest.permission.CAMERA}, PERMISSION_REQUEST_CODE);
                    } else {
                        runJs("if (window.onCameraPermissionGranted) { window.onCameraPermissionGranted(); }");
                    }
                } else {
                    runJs("if (window.onCameraPermissionGranted) { window.onCameraPermissionGranted(); }");
                }
            });
        }

        @JavascriptInterface
        public boolean hasCameraPermission() {
            if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.M) {
                return checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED;
            }
            return true;
        }

        @JavascriptInterface
        public void openAppSettings() {
            runOnUiThread(() -> {
                try {
                    Intent intent = new Intent(android.provider.Settings.ACTION_APPLICATION_DETAILS_SETTINGS);
                    intent.setData(Uri.parse("package:" + getPackageName()));
                    startActivity(intent);
                } catch (Exception e) {
                    Toast.makeText(MainActivity.this, "설정 화면을 열 수 없습니다.", Toast.LENGTH_SHORT).show();
                }
            });
        }

        @JavascriptInterface
        public void lockLandscape() {
            runOnUiThread(() -> {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_LANDSCAPE);
                hideSystemUI();
            });
        }

        @JavascriptInterface
        public void lockPortrait() {
            runOnUiThread(() -> {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_PORTRAIT);
                showSystemUI();
            });
        }

        @JavascriptInterface
        public void unlockOrientation() {
            runOnUiThread(() -> {
                setRequestedOrientation(ActivityInfo.SCREEN_ORIENTATION_UNSPECIFIED);
            });
        }

        @JavascriptInterface
        public void vibrate(int ms) {
            if (mVibrator != null) {
                if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
                    mVibrator.vibrate(VibrationEffect.createOneShot(ms, VibrationEffect.DEFAULT_AMPLITUDE));
                } else {
                    mVibrator.vibrate(ms);
                }
            }
        }

        @JavascriptInterface
        public void showToast(String message) {
            runOnUiThread(() -> Toast.makeText(MainActivity.this, message, Toast.LENGTH_SHORT).show());
        }

        @JavascriptInterface
        public boolean isNativeApp() {
            return true;
        }

        @JavascriptInterface
        public String getAppVersionName() {
            try {
                return getPackageManager().getPackageInfo(getPackageName(), 0).versionName;
            } catch (Exception e) {
                return "0.0.0";
            }
        }

        @JavascriptInterface
        public int getAppVersionCode() {
            try {
                return getPackageManager().getPackageInfo(getPackageName(), 0).versionCode;
            } catch (Exception e) {
                return 0;
            }
        }

        @JavascriptInterface
        public void downloadAndInstallApk(String url) {
            MainActivity.this.downloadAndInstallApk(url);
        }
    }

    private void hideSystemUI() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                controller.hide(WindowInsets.Type.statusBars() | WindowInsets.Type.navigationBars());
                controller.setSystemBarsBehavior(WindowInsetsController.BEHAVIOR_SHOW_TRANSIENT_BARS_BY_SWIPE);
            }
        } else {
            getWindow().getDecorView().setSystemUiVisibility(
                    View.SYSTEM_UI_FLAG_IMMERSIVE_STICKY
                            | View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                            | View.SYSTEM_UI_FLAG_LAYOUT_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN
                            | View.SYSTEM_UI_FLAG_HIDE_NAVIGATION
                            | View.SYSTEM_UI_FLAG_FULLSCREEN
            );
        }
    }

    private void showSystemUI() {
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController controller = getWindow().getInsetsController();
            if (controller != null) {
                controller.show(WindowInsets.Type.statusBars() | WindowInsets.Type.navigationBars());
            }
        } else {
            getWindow().getDecorView().setSystemUiVisibility(View.SYSTEM_UI_FLAG_VISIBLE);
        }
    }
}
