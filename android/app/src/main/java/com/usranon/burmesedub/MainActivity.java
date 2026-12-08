package com.usranon.burmesedub;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.webkit.WebChromeClient;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;

import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Burmese Dub: a thin app around the screen that the Python tool serves on this phone.
 * It starts the tool inside Termux (RUN_COMMAND), waits until it answers, then shows it.
 */
public class MainActivity extends Activity {
    private static final String BASE = "http://127.0.0.1:8765/";
    private static final String PERM = "com.termux.permission.RUN_COMMAND";
    private static final String TERMUX_HOME = "/data/data/com.termux/files/home";
    private static final String TERMUX_BASH = "/data/data/com.termux/files/usr/bin/bash";

    private WebView web;
    private final Handler main = new Handler(Looper.getMainLooper());
    private boolean started = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        web = new WebView(this);
        setContentView(web);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        web.setWebViewClient(new WebViewClient());
        web.setWebChromeClient(new WebChromeClient());
        showMessage("Starting Burmese Dub ...", "");
        if (Build.VERSION.SDK_INT >= 23 && checkSelfPermission(PERM) != PackageManager.PERMISSION_GRANTED) {
            requestPermissions(new String[]{PERM}, 1);
        } else {
            begin();
        }
    }

    @Override
    public void onRequestPermissionsResult(int code, String[] perms, int[] results) {
        begin();
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (started && web.getUrl() == null) {
            begin();
        }
    }

    private void begin() {
        started = true;
        new Thread(new Runnable() {
            @Override
            public void run() {
                if (!ping()) {
                    startTermuxServer();
                    for (int i = 0; i < 45 && !ping(); i++) {
                        sleep(1000);
                    }
                }
                final boolean up = ping();
                main.post(new Runnable() {
                    @Override
                    public void run() {
                        if (up) {
                            web.loadUrl(BASE);
                        } else {
                            showHelp();
                        }
                    }
                });
            }
        }).start();
    }

    private boolean ping() {
        try {
            HttpURLConnection c = (HttpURLConnection) new URL(BASE + "api/ping").openConnection();
            c.setConnectTimeout(1000);
            c.setReadTimeout(1500);
            boolean ok = c.getResponseCode() == 200;
            c.disconnect();
            return ok;
        } catch (Exception e) {
            return false;
        }
    }

    private void startTermuxServer() {
        try {
            Intent i = new Intent("com.termux.RUN_COMMAND");
            i.setClassName("com.termux", "com.termux.app.RunCommandService");
            i.putExtra("com.termux.RUN_COMMAND_PATH", TERMUX_BASH);
            i.putExtra("com.termux.RUN_COMMAND_ARGUMENTS", new String[]{"-lc",
                    "termux-wake-lock; cd \"$HOME/burmese-dub\" && exec python bd_server.py"});
            i.putExtra("com.termux.RUN_COMMAND_WORKDIR", TERMUX_HOME);
            i.putExtra("com.termux.RUN_COMMAND_BACKGROUND", true);
            startService(i);
        } catch (Exception e) {
            // Termux missing or not allowed: the help page explains what to do
        }
    }

    private void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ignored) {
        }
    }

    private void showMessage(String title, String body) {
        String html = "<html><body style='font-family:sans-serif;padding:28px;text-align:center'>"
                + "<h2>" + title + "</h2><p style='color:#555'>" + body + "</p></body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    private void showHelp() {
        String html = "<html><body style='font-family:sans-serif;padding:22px;line-height:1.5'>"
                + "<h2>Burmese Dub could not start</h2>"
                + "<p>This app is the screen for the Burmese Dub tool that runs inside <b>Termux</b>.</p>"
                + "<ol>"
                + "<li>Install <b>Termux</b> from F-Droid (not the Play Store).</li>"
                + "<li>Open Termux and paste:<br><code style='background:#eee;padding:4px;display:block;margin:6px 0;word-break:break-all'>"
                + "curl -fsSL https://raw.githubusercontent.com/usranon/burmese-dub/main/install.sh | bash</code></li>"
                + "<li>When it says <i>Done</i>, close Termux completely, then open this app again and tap <b>Allow</b> "
                + "when it asks to run commands in Termux.</li>"
                + "</ol>"
                + "<p>Or start it by hand: in Termux run <code>cd ~/burmese-dub &amp;&amp; python bd_server.py</code>, "
                + "then come back to this app.</p>"
                + "</body></html>";
        web.loadDataWithBaseURL(null, html, "text/html", "utf-8", null);
    }

    @Override
    public void onBackPressed() {
        if (web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }
}
