package com.modifierchess.app;

import android.app.Activity;
import android.content.ActivityNotFoundException;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.database.Cursor;
import android.graphics.drawable.ColorDrawable;
import android.net.Uri;
import android.net.wifi.WifiManager;
import android.os.Build;
import android.os.Bundle;
import android.provider.OpenableColumns;
import android.view.View;
import android.view.Window;
import android.view.WindowManager;
import android.webkit.JavascriptInterface;
import android.webkit.WebView;
import android.widget.Toast;

import com.chaquo.python.PyObject;
import com.chaquo.python.Python;
import com.chaquo.python.android.AndroidPlatform;

import org.json.JSONArray;

import java.io.File;
import java.io.FileInputStream;
import java.io.FileOutputStream;
import java.io.IOException;
import java.io.InputStream;
import java.io.OutputStream;
import java.net.Inet4Address;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.SocketException;
import java.nio.charset.StandardCharsets;
import java.util.Collections;

/** Shows the touch interface (assets/index.html) and connects it to the Python game code. */
public class MainActivity extends Activity {
    private static final int SAVE = 1, OPEN = 2;
    private WebView web;
    private PyObject game;
    private WifiManager.MulticastLock multicast;

    @Override
    protected void onCreate(Bundle saved) {
        super.onCreate(saved);
        if (!Python.isStarted()) Python.start(new AndroidPlatform(getApplicationContext()));
        game = Python.getInstance().getModule("mobile");

        WifiManager wifi = (WifiManager) getApplicationContext().getSystemService(Context.WIFI_SERVICE);
        if (wifi != null) {
            multicast = wifi.createMulticastLock("modifier-chess");
            multicast.setReferenceCounted(false);
        }

        web = new WebView(this);
        applyTheme(prefs().getBoolean("dark", true));
        web.getSettings().setJavaScriptEnabled(true);
        web.getSettings().setDomStorageEnabled(true);
        web.getSettings().setTextZoom(100);
        web.addJavascriptInterface(new Bridge(), "Native");
        setContentView(web);
        web.loadUrl("file:///android_asset/index.html");
    }

    @Override
    protected void onStart() {
        super.onStart();
        if (multicast != null) multicast.acquire();
    }

    @Override
    protected void onStop() {
        if (multicast != null) multicast.release();
        super.onStop();
    }

    @Override
    protected void onDestroy() {
        if (isFinishing()) {
            game.callAttr("call", "{\"cmd\":\"leave\"}");
            stopService(new Intent(this, GameService.class));
        }
        web.destroy();
        super.onDestroy();
    }

    @Override
    public void onBackPressed() {
        web.evaluateJavascript("window.onBack ? onBack() : true", result -> {
            if ("true".equals(result)) finish();
        });
    }

    private SharedPreferences prefs() {
        return getSharedPreferences("settings", MODE_PRIVATE);
    }

    /** Colours everything around the page: status bar, navigation bar and the empty window. */
    private void applyTheme(boolean dark) {
        int color = getColor(dark ? R.color.background : R.color.background_light);
        web.setBackgroundColor(color);
        Window window = getWindow();
        window.setBackgroundDrawable(new ColorDrawable(color));
        window.setStatusBarColor(color);
        int flags = dark ? 0 : View.SYSTEM_UI_FLAG_LIGHT_STATUS_BAR;
        // Android 7 has no dark navigation icons, so its navigation bar stays dark.
        if (Build.VERSION.SDK_INT >= 26) {
            window.setNavigationBarColor(color);
            if (!dark) flags |= View.SYSTEM_UI_FLAG_LIGHT_NAVIGATION_BAR;
        }
        window.getDecorView().setSystemUiVisibility(flags);
    }

    // ----- Ruleset and replay files, through Android's own file picker.
    private File cached(String name) {
        return new File(getCacheDir(), name);
    }

    private void toast(String text) {
        runOnUiThread(() -> Toast.makeText(getApplicationContext(), text, Toast.LENGTH_LONG).show());
    }

    /** Custom file endings have no type that Android knows, so any file can be picked. */
    private void pickFile(String action, String title, int request) {
        Intent pick = new Intent(action).addCategory(Intent.CATEGORY_OPENABLE)
                .setType(request == SAVE ? "application/octet-stream" : "*/*");
        if (title != null) pick.putExtra(Intent.EXTRA_TITLE, title);
        runOnUiThread(() -> {
            try {
                startActivityForResult(pick, request);
            } catch (ActivityNotFoundException e) {
                toast("This device has no app for choosing files.");
            }
        });
    }

    @Override
    protected void onActivityResult(int request, int result, Intent data) {
        super.onActivityResult(request, result, data);
        if (result != RESULT_OK || data == null || data.getData() == null) return;
        Uri uri = data.getData();
        // Cloud folders can be slow, so not on the screen's own thread.
        new Thread(() -> {
            String name = displayName(uri);
            try {
                if (request == SAVE) {
                    try (InputStream in = new FileInputStream(cached("save"));
                         OutputStream out = getContentResolver().openOutputStream(uri, "wt")) {
                        copy(in, out);
                    }
                    toast("Saved: " + name);
                } else if (request == OPEN) {
                    try (InputStream in = getContentResolver().openInputStream(uri);
                         OutputStream out = new FileOutputStream(cached("open"))) {
                        copy(in, out);
                    }
                    game.callAttr("opened", cached("open").getPath(), name);
                }
            } catch (IOException | RuntimeException e) {
                toast(request == SAVE ? "The file could not be saved." : "The file could not be opened.");
            }
        }).start();
    }

    private static void copy(InputStream in, OutputStream out) throws IOException {
        if (in == null || out == null) throw new IOException("no such file");
        byte[] part = new byte[65536];
        long total = 0;
        for (int n; (n = in.read(part)) > 0; out.write(part, 0, n)) {
            total += n;
            if (total > 40_000_000) throw new IOException("too large");  // never one of ours
        }
    }

    private String displayName(Uri uri) {
        String[] column = {OpenableColumns.DISPLAY_NAME};
        try (Cursor c = getContentResolver().query(uri, column, null, null, null)) {
            if (c != null && c.moveToFirst() && c.getString(0) != null) return c.getString(0);
        } catch (RuntimeException e) {
            // Some file apps don't tell.
        }
        return "file";
    }

    private void showPlaying(boolean playing) {
        if (isFinishing() || isDestroyed()) return;
        Intent service = new Intent(this, GameService.class);
        if (playing) {
            getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            try {
                if (Build.VERSION.SDK_INT >= 26) startForegroundService(service);
                else startService(service);
            } catch (IllegalStateException e) {
                // Not allowed from the background; the game still works on screen.
            }
        } else {
            getWindow().clearFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
            stopService(service);
        }
    }

    /** The functions the interface can call. They run on a WebView thread. */
    private class Bridge {
        @JavascriptInterface
        public String call(String json) {
            return game.callAttr("call", json).toString();
        }

        /** IPv4 [address, broadcast address] of each local network, hotspot included. */
        @JavascriptInterface
        public String networks() {
            JSONArray out = new JSONArray();
            try {
                for (NetworkInterface n : Collections.list(NetworkInterface.getNetworkInterfaces())) {
                    if (!n.isUp() || n.isLoopback()) continue;
                    for (InterfaceAddress a : n.getInterfaceAddresses()) {
                        if (a.getAddress() instanceof Inet4Address && a.getBroadcast() != null
                                && a.getAddress().isSiteLocalAddress())
                            out.put(new JSONArray().put(a.getAddress().getHostAddress())
                                    .put(a.getBroadcast().getHostAddress()));
                    }
                }
            } catch (SocketException | NullPointerException e) {
                // No networks: the list stays empty.
            }
            return out.toString();
        }

        @JavascriptInterface
        public void setDark(boolean dark) {
            prefs().edit().putBoolean("dark", dark).apply();
            runOnUiThread(() -> {
                if (!isDestroyed()) applyTheme(dark);
            });
        }

        @JavascriptInterface
        public void setPlaying(boolean playing) {
            runOnUiThread(() -> showPlaying(playing));
        }

        @JavascriptInterface
        public void saveFile(String name, String text) {
            try (OutputStream out = new FileOutputStream(cached("save"))) {
                out.write(text.getBytes(StandardCharsets.UTF_8));
            } catch (IOException e) {
                toast("The file could not be saved.");
                return;
            }
            pickFile(Intent.ACTION_CREATE_DOCUMENT, name, SAVE);
        }

        @JavascriptInterface
        public void openFile() {
            pickFile(Intent.ACTION_OPEN_DOCUMENT, null, OPEN);
        }

        @JavascriptInterface
        public void share(String text) {
            Intent send = new Intent(Intent.ACTION_SEND).setType("text/plain").putExtra(Intent.EXTRA_TEXT, text);
            runOnUiThread(() -> startActivity(Intent.createChooser(send, null)));
        }
    }
}
