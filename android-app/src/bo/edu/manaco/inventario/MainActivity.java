package bo.edu.manaco.inventario;

import android.app.*;
import android.content.*;
import android.graphics.Color;
import android.net.*;
import android.os.Bundle;
import android.view.View;
import android.webkit.*;
import android.widget.*;
import java.net.URI;
import java.util.Locale;

public class MainActivity extends Activity {
    private static final String KEY_SERVER_URL = "server_url";
    private WebView webView;
    private SharedPreferences prefs;
    private LinearLayout errorOverlay;
    private TextView failedUrlView;
    private String configuredOrigin, lastSafeGetUrl, lastFailedUrl;
    private boolean hasMainFrameError;
    private volatile boolean lastMainFrameNavWasGet;
    private ConnectivityManager.NetworkCallback networkCallback;
    private ConnectivityManager connectivity;

    private static boolean privateV4(String host) {
        String[] parts = host.split("\\.", -1);
        if (parts.length != 4) return false;
        int[] octets = new int[4];
        for (int i=0; i<4; i++) {
            if (!parts[i].matches("[0-9]{1,3}")) return false;
            octets[i] = Integer.parseInt(parts[i]);
            if (octets[i] > 255 || (parts[i].length()>1 && parts[i].startsWith("0"))) return false;
        }
        return octets[0]==10 || (octets[0]==172 && octets[1]>=16 && octets[1]<=31)
            || (octets[0]==192 && octets[1]==168);
    }
    public static String normalizeAndValidateServerUrl(String rawInput) {
        if (rawInput == null) return null;
        String raw = rawInput.trim();
        if (!raw.contains("://")) {
            String candidate = raw.replaceFirst(":[0-9]+/?$", "").replaceFirst("/$", "");
            if (privateV4(candidate)) raw = "http://" + raw;
            else if (candidate.toLowerCase(Locale.ROOT).matches("[a-z0-9-]+\\.trycloudflare\\.com"))
                raw = "https://" + raw;
        }
        try {
            URI uri = new URI(raw);
            String scheme = uri.getScheme(), host = uri.getHost();
            if (scheme==null || host==null || host.isEmpty() || uri.getRawUserInfo()!=null
                || uri.getRawQuery()!=null || uri.getRawFragment()!=null
                || !(uri.getRawPath().isEmpty() || uri.getRawPath().equals("/"))) return null;
            scheme=scheme.toLowerCase(Locale.ROOT); host=host.toLowerCase(Locale.ROOT);
            int port=uri.getPort();
            if (port==0 || port < -1 || port>65535 || uri.getRawAuthority().endsWith(":")) return null;
            if (scheme.equals("http")) {
                if (!(host.equals("localhost") || host.equals("127.0.0.1") || host.equals("[::1]")
                      || host.equals("::1") || privateV4(host))) return null;
            } else if (scheme.equals("https")) {
                if (!host.startsWith("[") && (host.length()>253 || !host.matches("(?i)[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*"))) return null;
                if (host.matches("[0-9.]+")) {
                    String[] octets=host.split("\\.",-1);
                    if (octets.length!=4) return null;
                    for (String o:octets) if (o.isEmpty() || o.length()>3 || Integer.parseInt(o)>255) return null;
                }
            } else return null;
            return scheme + "://" + host + (port==-1 ? "" : ":"+port);
        } catch (Exception e) { return null; }
    }
    private static String origin(String url) {
        try {
            URI uri=new URI(url);
            String scheme=uri.getScheme().toLowerCase(Locale.ROOT);
            if (!scheme.equals("http") && !scheme.equals("https")) return "";
            return scheme+"://"+uri.getHost().toLowerCase(Locale.ROOT)+":"+
                (uri.getPort()==-1 ? (scheme.equals("https")?443:80):uri.getPort());
        } catch (Exception e) { return ""; }
    }
    @Override public void onCreate(Bundle state) {
        super.onCreate(state);
        prefs=getSharedPreferences("manaco_prefs", MODE_PRIVATE);
        FrameLayout root=new FrameLayout(this);
        webView=new WebView(this);
        root.addView(webView,new FrameLayout.LayoutParams(-1,-1));
        WebSettings settings=webView.getSettings();
        settings.setJavaScriptEnabled(true); settings.setDomStorageEnabled(true);
        settings.setCacheMode(WebSettings.LOAD_DEFAULT);
        settings.setAllowFileAccess(false); settings.setAllowContentAccess(false);
        settings.setMixedContentMode(WebSettings.MIXED_CONTENT_NEVER_ALLOW);
        webView.setWebChromeClient(new WebChromeClient());
        webView.setWebViewClient(new InternalWebViewClient(this));
        webView.setDownloadListener((url,ua,disposition,mime,length) ->
            Toast.makeText(this,R.string.export_browser_notice,Toast.LENGTH_LONG).show());
        errorOverlay=new LinearLayout(this);
        errorOverlay.setOrientation(LinearLayout.VERTICAL);
        errorOverlay.setClickable(true);
        errorOverlay.setGravity(android.view.Gravity.CENTER);
        errorOverlay.setPadding(32,32,32,32);
        errorOverlay.setBackgroundColor(Color.rgb(245,245,240));
        TextView title=new TextView(this); title.setText(R.string.err_title);
        title.setTextColor(Color.rgb(37,50,44)); title.setTextSize(24);
        errorOverlay.addView(title);
        TextView message=new TextView(this); message.setText(R.string.err_message);
        message.setTextColor(Color.rgb(93,105,96)); errorOverlay.addView(message);
        failedUrlView=new TextView(this); errorOverlay.addView(failedUrlView);
        Button retry=new Button(this); retry.setText(R.string.btn_retry);
        retry.setOnClickListener(v -> recover()); errorOverlay.addView(retry);
        Button change=new Button(this); change.setText(R.string.btn_change_server);
        change.setOnClickListener(v -> showServerUrlDialog(true)); errorOverlay.addView(change);
        errorOverlay.setVisibility(View.GONE); root.addView(errorOverlay,new FrameLayout.LayoutParams(-1,-1));
        setContentView(root);
        connectivity=(ConnectivityManager)getSystemService(CONNECTIVITY_SERVICE);
        networkCallback=new RecoveryNetworkCallback(this);
        connectivity.registerDefaultNetworkCallback(networkCallback);
        String saved=normalizeAndValidateServerUrl(prefs.getString(KEY_SERVER_URL,""));
        if (saved==null) showServerUrlDialog(false); else connect(saved);
    }
    private static class RecoveryNetworkCallback extends ConnectivityManager.NetworkCallback {
        private final MainActivity activity;
        RecoveryNetworkCallback(MainActivity activity) { this.activity=activity; }
        @Override public void onAvailable(Network network) {
            activity.runOnUiThread(() -> {
                if (activity.hasMainFrameError && activity.errorOverlay.getVisibility()==View.VISIBLE)
                    activity.recover();
            });
        }
    }
    private void connect(String url) {
        configuredOrigin=origin(url);
        lastSafeGetUrl=url+"/"; lastFailedUrl=lastSafeGetUrl;
        hasMainFrameError=false; errorOverlay.setVisibility(View.GONE);
        lastMainFrameNavWasGet=true; webView.loadUrl(lastSafeGetUrl);
    }
    private void recover() {
        if (lastSafeGetUrl==null) return;
        lastMainFrameNavWasGet=true;
        webView.loadUrl(lastFailedUrl!=null?lastFailedUrl:lastSafeGetUrl);
    }
    private void showServerUrlDialog(boolean cancellable) {
        EditText input=new EditText(this); input.setSingleLine(true);
        input.setHint(R.string.server_dialog_hint);
        if (cancellable) input.setText(prefs.getString(KEY_SERVER_URL,""));
        AlertDialog dialog=new AlertDialog.Builder(this).setTitle(R.string.server_dialog_title)
            .setView(input).setCancelable(cancellable)
            .setPositiveButton(R.string.btn_connect,null).setNeutralButton(R.string.btn_paste,null)
            .setNegativeButton(cancellable?R.string.btn_cancel:R.string.btn_exit,(d,w)->{if(!cancellable)finish();}).create();
        dialog.setOnShowListener(d -> {
            dialog.getButton(AlertDialog.BUTTON_NEUTRAL).setOnClickListener(v -> {
                ClipboardManager clipboard=(ClipboardManager)getSystemService(CLIPBOARD_SERVICE);
                if (clipboard.hasPrimaryClip() && clipboard.getPrimaryClip().getItemCount()>0)
                    input.setText(clipboard.getPrimaryClip().getItemAt(0).coerceToText(this));
                else Toast.makeText(this,"Portapapeles vacío",Toast.LENGTH_SHORT).show();
            });
            dialog.getButton(AlertDialog.BUTTON_POSITIVE).setOnClickListener(v -> {
                String valid=normalizeAndValidateServerUrl(input.getText().toString());
                if (valid==null) { Toast.makeText(this,R.string.invalid_uri_message,Toast.LENGTH_LONG).show(); return; }
                if (!origin(valid).equals(configuredOrigin)) webView.clearCache(true);
                prefs.edit().putString(KEY_SERVER_URL,valid).apply();
                dialog.dismiss(); connect(valid);
            });
        }); dialog.show();
    }
    private void showError(WebResourceRequest request) {
        hasMainFrameError=true;
        lastMainFrameNavWasGet="GET".equalsIgnoreCase(request.getMethod());
        lastFailedUrl=lastMainFrameNavWasGet?request.getUrl().toString():lastSafeGetUrl;
        failedUrlView.setText(lastFailedUrl); errorOverlay.setVisibility(View.VISIBLE);
    }
    private static class InternalWebViewClient extends WebViewClient {
        private final MainActivity activity;
        InternalWebViewClient(MainActivity activity) { this.activity=activity; }
        @Override public boolean shouldOverrideUrlLoading(WebView view,WebResourceRequest request) {
            String scheme=request.getUrl().getScheme();
            if (!"http".equals(scheme) && !"https".equals(scheme)) return true;
            if (origin(request.getUrl().toString()).equals(activity.configuredOrigin)) {
                if(request.isForMainFrame()) {
                    activity.lastMainFrameNavWasGet="GET".equalsIgnoreCase(request.getMethod());
                    if(activity.lastMainFrameNavWasGet) activity.lastSafeGetUrl=request.getUrl().toString();
                } return false;
            }
            if ("https".equals(scheme)) try { activity.startActivity(new Intent(Intent.ACTION_VIEW,request.getUrl())); } catch (ActivityNotFoundException e) { }
            return true;
        }
        @Override public WebResourceResponse shouldInterceptRequest(WebView view,WebResourceRequest request) {
            if(request.isForMainFrame() && !"GET".equalsIgnoreCase(request.getMethod())) activity.lastMainFrameNavWasGet=false;
            return null;
        }
        @Override public void onPageStarted(WebView view,String url,android.graphics.Bitmap icon) { activity.hasMainFrameError=false; }
        @Override public void onReceivedError(WebView view,WebResourceRequest request,WebResourceError error) {
            if(request.isForMainFrame()) activity.showError(request);
        }
        @Override public void onReceivedHttpError(WebView view,WebResourceRequest request,WebResourceResponse response) {
            if(request.isForMainFrame() && response.getStatusCode()>=502 && response.getStatusCode()<=504) activity.showError(request);
        }
        @Override public void onPageFinished(WebView view,String url) {
            if(!activity.hasMainFrameError) {
                activity.errorOverlay.setVisibility(View.GONE); activity.webView.setVisibility(View.VISIBLE);
                if(activity.lastMainFrameNavWasGet && origin(url).equals(activity.configuredOrigin)) activity.lastSafeGetUrl=url;
            }
        }
    }
    @Override public void onBackPressed() {
        if(errorOverlay.getVisibility()==View.VISIBLE || !webView.canGoBack())
            new AlertDialog.Builder(this).setTitle(R.string.exit_title).setMessage(R.string.exit_message)
                .setPositiveButton(R.string.btn_exit,(d,w)->finish())
                .setNeutralButton(R.string.btn_change_server,(d,w)->showServerUrlDialog(true))
                .setNegativeButton(R.string.btn_cancel,null).show();
        else webView.goBack();
    }
    @Override public void onDestroy() {
        try { connectivity.unregisterNetworkCallback(networkCallback); } catch(Exception e) { }
        webView.destroy(); super.onDestroy();
    }
}
