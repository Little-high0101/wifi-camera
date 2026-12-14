package com.wificam.bridge;

import android.Manifest;
import android.app.Activity;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.os.Build;
import android.os.Bundle;
import android.os.Handler;
import android.os.Looper;
import android.view.LayoutInflater;
import android.view.SurfaceHolder;
import android.view.SurfaceView;
import android.view.View;
import android.view.WindowManager;
import android.view.inputmethod.EditorInfo;
import android.view.inputmethod.InputMethodManager;
import android.widget.Button;
import android.widget.EditText;
import android.widget.LinearLayout;
import android.widget.ProgressBar;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.LinkedHashMap;
import java.util.List;
import java.util.Map;
import java.util.regex.Pattern;

/**
 * 单屏界面：扫描态（状态卡 + 电脑列表 + 手动 IP）⇄ 推流态（预览 + 状态 + 断开连接）。
 *
 * 纯平台控件（LinearLayout / SurfaceView / TextView / Button / EditText），不依赖 AndroidX。
 */
public class MainActivity extends Activity implements StreamingService.UiListener {

    private static final int REQ_PERM = 1001;
    private static final String PREFS = "wificam_prefs";
    private static final String KEY_PERM_ASKED = "perm_asked";

    private static final Pattern IPV4 = Pattern.compile(
            "^((25[0-5]|2[0-4]\\d|1\\d{2}|[1-9]?\\d)\\.){3}(25[0-5]|2[0-4]\\d|1\\d{2}|[1-9]?\\d)$");

    private static final int COLOR_TEXT_PRIMARY = 0xFFF8FAFC;
    private static final int COLOR_ACCENT = 0xFF60A5FA;
    private static final int COLOR_SUCCESS = 0xFF4ADE80;
    private static final int COLOR_WARNING = 0xFFFBBF24;
    private static final int COLOR_DANGER = 0xFFF87171;

    // 扫描态
    private View scanRoot;
    private TextView tvScanDot;
    private TextView tvScanStatus;
    private TextView tvScanHint;
    private ProgressBar pbScan;
    private TextView tvFoundLabel;
    private TextView tvEmpty;
    private TextView btnRescan;
    private LinearLayout listComputers;
    private EditText etManualIp;
    private Button btnManualConnect;

    // 推流态
    private View streamRoot;
    private TextView tvStreamPill;
    private SurfaceView previewView;
    private TextView tvStreamStatus;
    private TextView tvStreamSub;
    private Button btnDisconnect;

    private final Handler uiHandler = new Handler(Looper.getMainLooper());
    private final Discovery discovery = new Discovery();
    private final Map<String, Discovery.Device> devices = new LinkedHashMap<>();

    private boolean streamUi = false;
    private boolean connecting = false;
    private boolean serviceStarted = false;
    private boolean scanRunning = false;

    private int scanToken = 0;
    private int nextSession = 0;
    private int currentSession = 0;

    private String pendingName;
    private String pendingIp;
    private int pendingVideoPort = Discovery.DEFAULT_VIDEO_PORT;

    /** Surface 回调延迟时的兜底：1.5 秒后仍未就绪也启动推流（此时无预览，但画面仍会发送）。 */
    private final Runnable startFallback = new Runnable() {
        @Override
        public void run() {
            if (streamUi && !serviceStarted && pendingIp != null) {
                startStreamService();
            }
        }
    };

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        setContentView(R.layout.activity_main);

        // 保持屏幕常亮：熄屏会暂停相机采集
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        bindViews();
        setupPreviewCallback();
        setupListeners();

        if (StreamingService.isStreaming()) {
            // Activity 重建（如配置变化）而旧服务仍在推流：旧服务没有新预览 Surface，
            // 停止旧会话，等新 Surface 就绪后自动重连同一台电脑（PC 端支持推流端重启）。
            String name = StreamingService.getTargetName();
            String ip = StreamingService.getTargetIp();
            int port = StreamingService.getTargetVideoPort();
            try {
                stopService(new Intent(this, StreamingService.class));
            } catch (Exception ignored) {
            }
            StreamingService.clearLastError();
            pendingName = name;
            pendingIp = ip;
            pendingVideoPort = port;
            enterStreamUi(name, ip);
        } else {
            maybeRequestPermissionsOnFirstRun();
            startScanning();
        }
    }

    private void bindViews() {
        scanRoot = findViewById(R.id.scanRoot);
        tvScanDot = findViewById(R.id.tvScanDot);
        tvScanStatus = findViewById(R.id.tvScanStatus);
        tvScanHint = findViewById(R.id.tvScanHint);
        pbScan = findViewById(R.id.pbScan);
        tvFoundLabel = findViewById(R.id.tvFoundLabel);
        tvEmpty = findViewById(R.id.tvEmpty);
        btnRescan = findViewById(R.id.btnRescan);
        listComputers = findViewById(R.id.listComputers);
        etManualIp = findViewById(R.id.etManualIp);
        btnManualConnect = findViewById(R.id.btnManualConnect);

        streamRoot = findViewById(R.id.streamRoot);
        tvStreamPill = findViewById(R.id.tvStreamPill);
        previewView = findViewById(R.id.previewView);
        tvStreamStatus = findViewById(R.id.tvStreamStatus);
        tvStreamSub = findViewById(R.id.tvStreamSub);
        btnDisconnect = findViewById(R.id.btnDisconnect);
    }

    private void setupPreviewCallback() {
        previewView.getHolder().addCallback(new SurfaceHolder.Callback() {
            @Override
            public void surfaceCreated(SurfaceHolder holder) {
                StreamingService.previewSurfaceRef = holder.getSurface();
                // 预览就绪后再启动服务，保证 CameraStreamer 能把预览 Surface 加进采集会话
                if (streamUi && !serviceStarted && pendingIp != null) {
                    startStreamService();
                } else if (streamUi) {
                    // App 从后台回到前台：SurfaceView 重建，把新预览挂到仍在进行的推流会话（不断流）
                    StreamingService.updatePreviewSurface(holder.getSurface());
                }
            }

            @Override
            public void surfaceChanged(SurfaceHolder holder, int format, int width, int height) {
            }

            @Override
            public void surfaceDestroyed(SurfaceHolder holder) {
                if (StreamingService.previewSurfaceRef == holder.getSurface()) {
                    StreamingService.previewSurfaceRef = null;
                }
                // 预览 Surface 销毁（App 切后台）：让采集会话摘掉预览、只保留编码输入，
                // 避免继续引用已失效的 Surface 导致采集停帧
                if (streamUi && serviceStarted) {
                    StreamingService.updatePreviewSurface(null);
                }
            }
        });
    }

    private void setupListeners() {
        btnRescan.setOnClickListener(v -> {
            if (streamUi) return;
            startScanning();
        });
        btnManualConnect.setOnClickListener(v -> onManualConnect());
        btnDisconnect.setOnClickListener(v -> disconnect());
        etManualIp.setOnEditorActionListener((v, actionId, event) -> {
            if (actionId == EditorInfo.IME_ACTION_DONE) {
                onManualConnect();
                return true;
            }
            return false;
        });
    }

    // ── 权限 ─────────────────────────────────────────────

    private String[] neededPermissions() {
        List<String> list = new ArrayList<>();
        list.add(Manifest.permission.CAMERA);
        if (Build.VERSION.SDK_INT >= 33) {
            list.add(Manifest.permission.POST_NOTIFICATIONS);
        }
        return list.toArray(new String[0]);
    }

    private boolean hasCameraPermission() {
        return checkSelfPermission(Manifest.permission.CAMERA) == PackageManager.PERMISSION_GRANTED;
    }

    private boolean hasAllPermissions() {
        for (String p : neededPermissions()) {
            if (checkSelfPermission(p) != PackageManager.PERMISSION_GRANTED) return false;
        }
        return true;
    }

    /** 首次进入时一次申请相机 + 通知权限（之后仅在需要推流且缺相机权限时再申请）。 */
    private void maybeRequestPermissionsOnFirstRun() {
        if (hasAllPermissions()) return;
        SharedPreferences sp = getSharedPreferences(PREFS, MODE_PRIVATE);
        if (sp.getBoolean(KEY_PERM_ASKED, false)) return;
        sp.edit().putBoolean(KEY_PERM_ASKED, true).apply();
        requestPermissions(neededPermissions(), REQ_PERM);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions,
                                           int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode != REQ_PERM) return;
        if (hasCameraPermission()) {
            // 用户点击电脑/手动连接后触发的授权：授权完成立即继续连接
            if (!streamUi && pendingIp != null) {
                String name = pendingName;
                String ip = pendingIp;
                int port = pendingVideoPort;
                connectTo(name == null ? ip : name, ip, port);
            } else if (!hasAllPermissions()) {
                Toast.makeText(this, "已授予相机权限；通知权限未开启，推流时可能看不到状态通知",
                        Toast.LENGTH_LONG).show();
            }
        } else {
            pendingName = null;
            pendingIp = null;
            Toast.makeText(this, "需要相机权限才能推流，请在系统设置中为「WiFi 摄像头」开启相机权限",
                    Toast.LENGTH_LONG).show();
        }
    }

    // ── 扫描态 ───────────────────────────────────────────

    private void startScanning() {
        devices.clear();
        listComputers.removeAllViews();
        tvEmpty.setVisibility(View.VISIBLE);
        tvEmpty.setText("正在搜索同一 WiFi 下的电脑…");
        tvFoundLabel.setText("发现的电脑");
        btnRescan.setEnabled(true);
        scanRunning = true;
        final int token = ++scanToken;
        setScanCard("正在寻找电脑…", COLOR_TEXT_PRIMARY, COLOR_ACCENT,
                "请确保平板与电脑连接同一 WiFi，且电脑端已打开「WiFi 摄像头」", true);
        discovery.startScan(new Discovery.Listener() {
            @Override
            public void onDevice(final Discovery.Device device) {
                uiHandler.post(() -> {
                    if (token != scanToken || streamUi) return;
                    onDeviceFound(device);
                });
            }

            @Override
            public void onScanFinished(final boolean foundAny) {
                uiHandler.post(() -> {
                    if (token != scanToken || streamUi) return;
                    scanRunning = false;
                    onScanFinished(foundAny);
                });
            }
        });
    }

    private void stopScanning() {
        scanToken++;
        scanRunning = false;
        discovery.stopScan();
    }

    private void onDeviceFound(Discovery.Device device) {
        boolean isNew = !devices.containsKey(device.ip);
        devices.put(device.ip, device);
        rebuildDeviceList();
        tvEmpty.setVisibility(View.GONE);
        tvFoundLabel.setText("发现的电脑（" + devices.size() + "）");
        if (isNew) {
            setScanCard("发现 " + devices.size() + " 台电脑", COLOR_TEXT_PRIMARY, COLOR_SUCCESS,
                    "点击电脑名称，立即开始推流", false);
        }
    }

    private void onScanFinished(boolean foundAny) {
        if (streamUi) return;
        if (devices.isEmpty()) {
            setScanCard("未找到电脑", COLOR_TEXT_PRIMARY, COLOR_WARNING,
                    "请确认平板与电脑在同一 WiFi、电脑端已启动且防火墙允许；也可以手动输入电脑 IP", false);
            tvEmpty.setVisibility(View.VISIBLE);
            tvEmpty.setText("没有发现电脑，请点击「重新搜索」或手动输入 IP");
        } else {
            setScanCard("发现 " + devices.size() + " 台电脑", COLOR_TEXT_PRIMARY, COLOR_SUCCESS,
                    "点击电脑名称，立即开始推流；也可重新搜索", false);
        }
    }

    private void rebuildDeviceList() {
        listComputers.removeAllViews();
        LayoutInflater inflater = LayoutInflater.from(this);
        for (Discovery.Device device : devices.values()) {
            View row = inflater.inflate(R.layout.item_computer, listComputers, false);
            TextView nameView = row.findViewById(R.id.tvPcName);
            TextView ipView = row.findViewById(R.id.tvPcIp);
            nameView.setText(device.name);
            String ipText = device.videoPort == Discovery.DEFAULT_VIDEO_PORT
                    ? device.ip : device.ip + " · 端口 " + device.videoPort;
            ipView.setText(ipText);
            row.setOnClickListener(v -> connectTo(device.name, device.ip, device.videoPort));
            listComputers.addView(row);
        }
    }

    private void setScanCard(String status, int statusColor, int dotColor, String hint,
                             boolean showProgress) {
        tvScanStatus.setText(status);
        tvScanStatus.setTextColor(statusColor);
        tvScanDot.setTextColor(dotColor);
        tvScanHint.setText(hint);
        pbScan.setVisibility(showProgress ? View.VISIBLE : View.GONE);
    }

    private void onManualConnect() {
        if (streamUi) return;
        String ip = etManualIp.getText().toString().trim();
        if (!isValidIpv4(ip)) {
            Toast.makeText(this, "请输入正确的电脑 IP，例如 192.168.1.100", Toast.LENGTH_SHORT).show();
            etManualIp.requestFocus();
            return;
        }
        hideKeyboard();
        connectTo(ip, ip, Discovery.DEFAULT_VIDEO_PORT);
    }

    private static boolean isValidIpv4(String ip) {
        if (ip == null || ip.isEmpty() || ip.length() > 15) return false;
        if (ip.equals("0.0.0.0")) return false;
        return IPV4.matcher(ip).matches();
    }

    private void hideKeyboard() {
        try {
            InputMethodManager imm =
                    (InputMethodManager) getSystemService(INPUT_METHOD_SERVICE);
            if (imm != null && etManualIp.getWindowToken() != null) {
                imm.hideSoftInputFromWindow(etManualIp.getWindowToken(), 0);
            }
        } catch (Exception ignored) {
        }
    }

    // ── 连接 / 推流态 ────────────────────────────────────

    private void connectTo(String name, String ip, int videoPort) {
        if (name == null || name.trim().isEmpty()) name = ip;
        if (!hasCameraPermission()) {
            pendingName = name;
            pendingIp = ip;
            pendingVideoPort = videoPort;
            requestPermissions(neededPermissions(), REQ_PERM);
            return;
        }
        pendingName = name;
        pendingIp = ip;
        pendingVideoPort = videoPort;
        stopScanning();
        enterStreamUi(name, ip);
    }

    private void enterStreamUi(String name, String ip) {
        streamUi = true;
        connecting = false;
        serviceStarted = false;
        currentSession = ++nextSession;
        uiHandler.removeCallbacks(startFallback);

        scanRoot.setVisibility(View.GONE);
        streamRoot.setVisibility(View.VISIBLE);

        tvStreamPill.setText("● 连接中");
        tvStreamPill.setTextColor(COLOR_ACCENT);
        tvStreamStatus.setText("正在连接 " + name + "…");
        tvStreamSub.setText("正在启动摄像头，请稍候…");
        btnDisconnect.setEnabled(true);

        // 正常情况下 surfaceCreated 会立即触发启动；这里兜底避免个别设备 Surface 回调延迟
        uiHandler.postDelayed(startFallback, 1500);
    }

    private void startStreamService() {
        if (serviceStarted || pendingIp == null) return;
        serviceStarted = true;
        connecting = true;
        uiHandler.removeCallbacks(startFallback);

        String name = pendingName == null ? pendingIp : pendingName;
        Intent intent = new Intent(this, StreamingService.class);
        intent.setAction(StreamingService.ACTION_START);
        intent.putExtra(StreamingService.EXTRA_IP, pendingIp);
        intent.putExtra(StreamingService.EXTRA_NAME, name);
        intent.putExtra(StreamingService.EXTRA_VIDEO_PORT, pendingVideoPort);
        intent.putExtra(StreamingService.EXTRA_SESSION, currentSession);
        try {
            if (Build.VERSION.SDK_INT >= 26) {
                startForegroundService(intent);
            } else {
                startService(intent);
            }
        } catch (Exception e) {
            serviceStarted = false;
            connecting = false;
            handleStreamFailure("无法启动推流服务：" + e.getMessage());
            return;
        }
        tvStreamStatus.setText("正在连接 " + name + "…");
        tvStreamSub.setText("正在启动摄像头，请稍候…");
    }

    private void showConnected(String name, String ip) {
        String display = (name == null || name.trim().isEmpty()) ? pendingName : name;
        if (display == null || display.trim().isEmpty()) display = "电脑";
        tvStreamPill.setText("● 推流中");
        tvStreamPill.setTextColor(COLOR_SUCCESS);
        tvStreamStatus.setText("已连接 " + display + " · 30fps");
        tvStreamSub.setText("画面正在发送到电脑端，请保持亮屏");
        btnDisconnect.setEnabled(true);
    }

    private void disconnect() {
        boolean needStop = serviceStarted || StreamingService.isStreaming();
        StreamingService.clearLastError();
        leaveStreamUi();
        if (needStop) {
            stopStreamingService();
        }
        startScanning();
    }

    /** 退出推流态：隐藏预览、清空待连接目标并让旧会话回调失效。 */
    private void leaveStreamUi() {
        uiHandler.removeCallbacks(startFallback);
        streamUi = false;
        connecting = false;
        serviceStarted = false;
        // 让旧会话（含正在停止的服务）发来的回调失效
        currentSession = ++nextSession;
        pendingName = null;
        pendingIp = null;
        pendingVideoPort = Discovery.DEFAULT_VIDEO_PORT;
        StreamingService.previewSurfaceRef = null;

        streamRoot.setVisibility(View.GONE);
        scanRoot.setVisibility(View.VISIBLE);

        tvFoundLabel.setText(devices.isEmpty() ? "发现的电脑" : "发现的电脑（" + devices.size() + "）");
        tvEmpty.setVisibility(devices.isEmpty() ? View.VISIBLE : View.GONE);
        if (devices.isEmpty()) {
            tvEmpty.setText("没有发现电脑，请点击「重新搜索」或手动输入 IP");
        }
    }

    private void stopStreamingService() {
        try {
            Intent intent = new Intent(this, StreamingService.class);
            intent.setAction(StreamingService.ACTION_STOP);
            startService(intent);
        } catch (Exception ignored) {
        }
    }

    /** 推流失败：回到扫描态并显示明确原因（不自动重扫，保留已发现列表供重试）。 */
    private void handleStreamFailure(String message) {
        StreamingService.clearLastError();
        if (streamUi) {
            leaveStreamUi();
        }
        String reason = (message == null || message.trim().isEmpty()) ? "未知错误" : message.trim();
        setScanCard("推流失败", COLOR_TEXT_PRIMARY, COLOR_DANGER,
                "原因：" + reason + "\n请检查相机是否被其他应用占用，或重新搜索后再试", false);
        if (devices.isEmpty()) {
            tvEmpty.setVisibility(View.VISIBLE);
            tvEmpty.setText("推流失败，请点击「重新搜索」或手动输入 IP");
        }
    }

    // ── 服务回调（主线程） ───────────────────────────────

    @Override
    public void onStreamState(boolean active, int session, String name, String ip) {
        if (session != currentSession || !streamUi) return;
        if (active) {
            connecting = false;
            serviceStarted = true;
            showConnected(name, ip);
        } else {
            // 通知栏「断开」等外部停止：回到扫描态并重新搜索
            leaveStreamUi();
            startScanning();
        }
    }

    @Override
    public void onStreamError(int session, String message) {
        if (session != currentSession || !streamUi) return;
        connecting = false;
        handleStreamFailure(message);
    }

    @Override
    public void onStreamStats(int session, String stats) {
        if (session != currentSession || !streamUi || connecting) return;
        tvStreamSub.setText(stats + " · 请保持亮屏");
    }

    // ── 生命周期 ─────────────────────────────────────────

    @Override
    protected void onStart() {
        super.onStart();
        StreamingService.setUiListener(this);
    }

    @Override
    protected void onResume() {
        super.onResume();
        if (!streamUi) return;
        if (StreamingService.isStreaming()) {
            connecting = false;
            showConnected(StreamingService.getTargetName(), StreamingService.getTargetIp());
            return;
        }
        String err = StreamingService.getLastError();
        if (err != null && StreamingService.getLastErrorSession() == currentSession) {
            handleStreamFailure(err);
            return;
        }
        if (serviceStarted && !connecting) {
            // 服务在后台被停止（如通知栏「断开」）：回到扫描态重新搜索
            leaveStreamUi();
            startScanning();
        }
    }

    @Override
    protected void onStop() {
        StreamingService.clearUiListener(this);
        super.onStop();
    }

    @Override
    @SuppressWarnings("deprecation")
    public void onBackPressed() {
        if (streamUi) {
            disconnect();
            return;
        }
        super.onBackPressed();
    }

    @Override
    protected void onDestroy() {
        uiHandler.removeCallbacks(startFallback);
        stopScanning();
        StreamingService.clearUiListener(this);
        if (isFinishing() && StreamingService.isStreaming()) {
            // 用户真正退出 App：停止推流（onDestroy 里清理，避免后台启动服务限制）
            try {
                stopService(new Intent(this, StreamingService.class));
            } catch (Exception ignored) {
            }
        }
        super.onDestroy();
    }
}
