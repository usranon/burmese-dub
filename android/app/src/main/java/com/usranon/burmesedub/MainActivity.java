package com.usranon.burmesedub;

import android.app.Activity;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Color;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.View;
import android.view.ViewGroup;
import android.webkit.WebChromeClient;
import android.webkit.WebResourceRequest;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.widget.FrameLayout;
import android.widget.ImageView;

import java.net.HttpURLConnection;
import java.net.URL;

/**
 * Burmese Dub: a thin app around the screen that the Python tool serves on this phone.
 * It starts the tool inside Termux (RUN_COMMAND), shows the logo until the screen is ready, and tells the tool
 * when it is closed so the tool (and Termux) stop by themselves.
 */
public class MainActivity extends Activity {
    private static final String BASE = "http://127.0.0.1:8765/";
    private static final String PERM = "com.termux.permission.RUN_COMMAND";
    private static final String TERMUX_HOME = "/data/data/com.termux/files/home";
    private static final String TERMUX_BASH = "/data/data/com.termux/files/usr/bin/bash";

    private FrameLayout root;
    private WebView web;
    private ImageView splash;
    private final Handler main = new Handler(Looper.getMainLooper());
    private boolean started = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        root = new FrameLayout(this);
        root.setBackgroundColor(Color.WHITE);

        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        web.setWebChromeClient(new WebChromeClient());
        web.setWebViewClient(new WebViewClient() {
            @Override
            public void onPageFinished(WebView view, String url) {
                if (url != null && url.startsWith(BASE)) {
                    hideSplash();
                }
            }

            @Override
            public boolean shouldOverrideUrlLoading(WebView view, WebResourceRequest request) {
                if (request.getUrl().toString().startsWith("burmesedub://retry")) {
                    showSplash();
                    begin();
                    return true;
                }
                return false;
            }
        });

        splash = new ImageView(this);
        splash.setImageResource(R.drawable.logo);
        splash.setBackgroundColor(Color.WHITE);
        splash.setScaleType(ImageView.ScaleType.CENTER_INSIDE);
        int pad = (int) (56 * getResources().getDisplayMetrics().density);
        splash.setPadding(pad, pad, pad, pad);

        root.addView(web, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        root.addView(splash, new FrameLayout.LayoutParams(ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        setContentView(root);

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
    protected void onStart() {
        super.onStart();
        if (started) {
            web.onResume();
            web.resumeTimers();
            new Thread(new Runnable() {
                @Override
                public void run() {
                    if (!ping()) {          // the tool stopped while the app was in the background
                        main.post(new Runnable() {
                            @Override
                            public void run() {
                                showSplash();
                            }
                        });
                        begin();
                    }
                }
            }).start();
        }
    }

    @Override
    protected void onStop() {
        super.onStop();
        web.onPause();
        web.pauseTimers();                  // no more "screen is open" signals while the app is not visible
        tellLeft();
    }

    @Override
    protected void onDestroy() {
        tellLeft();
        super.onDestroy();
    }

    private void showSplash() {
        splash.animate().cancel();
        splash.setAlpha(1f);
        splash.setVisibility(View.VISIBLE);
    }

    private void hideSplash() {
        splash.animate().alpha(0f).setDuration(250).withEndAction(new Runnable() {
            @Override
            public void run() {
                splash.setVisibility(View.GONE);
            }
        });
    }

    private void begin() {
        started = true;
        new Thread(new Runnable() {
            @Override
            public void run() {
                if (!ping()) {
                    startTermuxServer();
                    for (int i = 0; i < 60 && !ping(); i++) {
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
                            hideSplash();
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

    /** Tell the tool the screen was closed: it stops itself shortly after (unless a video is being made). */
    private void tellLeft() {
        new Thread(new Runnable() {
            @Override
            public void run() {
                try {
                    HttpURLConnection c = (HttpURLConnection) new URL(BASE + "api/leave").openConnection();
                    c.setRequestMethod("POST");
                    c.setDoOutput(true);
                    c.setConnectTimeout(800);
                    c.setReadTimeout(800);
                    c.getOutputStream().write("{}".getBytes());
                    c.getResponseCode();
                    c.disconnect();
                } catch (Exception ignored) {
                }
            }
        }).start();
    }

    private void startTermuxServer() {
        try {
            Intent i = new Intent("com.termux.RUN_COMMAND");
            i.setClassName("com.termux", "com.termux.app.RunCommandService");
            i.putExtra("com.termux.RUN_COMMAND_PATH", TERMUX_BASH);
            i.putExtra("com.termux.RUN_COMMAND_ARGUMENTS", new String[]{"-lc",
                    "termux-wake-lock; cd \"$HOME/burmese-dub\" && BD_IDLE=180 exec python bd_server.py"});
            i.putExtra("com.termux.RUN_COMMAND_WORKDIR", TERMUX_HOME);
            i.putExtra("com.termux.RUN_COMMAND_BACKGROUND", true);
            startService(i);
        } catch (Exception e) {
            // Termux missing or not allowed: the help page explains what to do
        }
    }

    private boolean installed(String pkg) {
        try {
            getPackageManager().getPackageInfo(pkg, 0);
            return true;
        } catch (Exception e) {
            return false;
        }
    }

    private void sleep(long ms) {
        try {
            Thread.sleep(ms);
        } catch (InterruptedException ignored) {
        }
    }

    private String mark(boolean ok) {
        return ok ? "<span style='color:#1b7f3b'>&#10003;</span>" : "<span style='color:#c0392b'>&#10007;</span>";
    }

    private void showHelp() {
        boolean termux = installed("com.termux");
        boolean perm = Build.VERSION.SDK_INT < 23 || checkSelfPermission(PERM) == PackageManager.PERMISSION_GRANTED;
        String html = "<html><body style='font-family:sans-serif;padding:22px;line-height:1.5'>"
                + "<h2>Burmese Dub could not start</h2>"
                + "<p>" + mark(termux) + " Termux is installed<br>"
                + mark(perm) + " Permission to run commands in Termux</p>"
                + "<ol>"
                + (termux ? "" : "<li>Install <b>Termux</b> from F-Droid (not the Play Store).</li>")
                + "<li>In Termux run:<br><code style='background:#eee;padding:4px;display:block;margin:6px 0;word-break:break-all'>"
                + "curl -fsSL https://raw.githubusercontent.com/usranon/burmese-dub/main/install.sh | bash</code></li>"
                + (perm ? "" : "<li>Android Settings &gt; Apps &gt; Burmese Dub &gt; Permissions: allow "
                + "<b>Run commands in Termux environment</b>.</li>")
                + "<li>Close Termux completely, then tap the button below.</li>"
                + "</ol>"
                + "<p><a href='burmesedub://retry' style='display:block;text-align:center;padding:14px;border:1px solid #111;"
                + "border-radius:12px;color:#111;text-decoration:none;font-weight:bold'>Try again</a></p>"
                + "<p style='color:#555'>Still stuck? In Termux run <code>cd ~/burmese-dub &amp;&amp; python bd_server.py</code> "
                + "and then tap Try again.</p>"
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
