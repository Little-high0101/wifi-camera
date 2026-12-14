package com.wificam.bridge;

import android.app.Notification;
import android.app.NotificationChannel;
import android.app.NotificationManager;
import android.app.PendingIntent;
import android.app.Service;
import android.content.Intent;
import android.content.pm.ServiceInfo;
import android.os.Build;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.util.Log;
import android.view.Surface;

/**
 * 推流前台服务：持有 CameraStreamer（采集 + H.264 硬编）与 UdpVideoSender。
 *
 * 为什么用前台服务：鸿蒙 / Android 8+ 对后台相机管控严格，必须有
 * foregroundServiceType=camera 的前台服务，切到微信 / 会议软件时画面才不会被冻结。
 *
 * 与界面的协作：
 * - 每次连接带一个 session 编号，静态回调里原样带回，MainActivity 丢弃过期会话的事件；
 * - 推流失败会设置 lastError 并停止服务，界面回到扫描态并显示明确原因；
 * - 通知栏「断开」也会停止推流，界面回到扫描态。
 */
public class StreamingService extends Service {

    private static final String TAG = "StreamingService";
    private static final String CHANNEL_ID = "wificam_stream";
    private static final int NOTIF_ID = 1001;

    public static final String ACTION_START = "com.wificam.bridge.action.START";
    public static final String ACTION_STOP = "com.wificam.bridge.action.STOP";
    public static final String EXTRA_IP = "extra_ip";
    public static final String EXTRA_NAME = "extra_name";
    public static final String EXTRA_VIDEO_PORT = "extra_video_port";
    public static final String EXTRA_SESSION = "extra_session";

    /** 界面状态回调（主线程触发）。 */
    public interface UiListener {
        void onStreamState(boolean active, int session, String name, String ip);

        void onStreamError(int session, String message);

        void onStreamStats(int session, String stats);
    }

    private static volatile boolean streaming = false;
    private static volatile String targetName = "";
    private static volatile String targetIp = "";
    private static volatile int targetVideoPort = Discovery.DEFAULT_VIDEO_PORT;
    private static volatile String lastError = null;
    private static volatile int lastErrorSession = 0;
    private static volatile UiListener uiListener = null;
    private static volatile StreamingService instance = null;

    public static boolean isStreaming() {
        return streaming;
    }

    public static String getTargetName() {
        return targetName;
    }

    public static String getTargetIp() {
        return targetIp;
    }

    public static int getTargetVideoPort() {
        return targetVideoPort;
    }

    /** 最近一次失败原因（用于界面回到前台时补显示）；成功启动后清空。 */
    public static String getLastError() {
        return lastError;
    }

    public static int getLastErrorSession() {
        return lastErrorSession;
    }

    public static void clearLastError() {
        lastError = null;
        lastErrorSession = 0;
    }

    public static void setUiListener(UiListener listener) {
        uiListener = listener;
    }

    public static void clearUiListener(UiListener listener) {
        if (uiListener == listener) uiListener = null;
    }

    /** 主界面预览用的 Surface（MainActivity 在 surfaceCreated 时写入）。 */
    public static volatile Surface previewSurfaceRef = null;

    private final Handler mainHandler = new Handler(Looper.getMainLooper());
    private volatile CameraStreamer streamer;
    private UdpVideoSender sender;
    private Thread statsThread;
    private boolean foregroundStarted = false;
    private int session = 0;

    /**
     * 预览 Surface 重建 / 摘除：
     * - surface 非空：App 从后台回到前台，把新 Surface 挂到正在进行的推流会话；
     * - surface 为 null：App 切到后台、预览 Surface 被销毁，重建为「仅编码」会话
     *   （避免采集会话继续引用已失效的预览 Surface）。
     * 两种情况都不会中断编码器与推流；首次启动前 / 未推流时为空操作。
     */
    public static void updatePreviewSurface(Surface surface) {
        StreamingService svc = instance;
        CameraStreamer c = svc == null ? null : svc.streamer;
        if (c != null) {
            c.updatePreviewSurface(surface);
        }
    }

    @Override
    public IBinder onBind(Intent intent) {
        return null;
    }

    @Override
    public void onCreate() {
        super.onCreate();
        instance = this;
        createChannel();
    }

    @Override
    public int onStartCommand(Intent intent, int flags, int startId) {
        String action = intent != null ? intent.getAction() : null;

        if (ACTION_STOP.equals(action)) {
            Log.i(TAG, "收到停止指令");
            stopStreaming(true);
            stopSelf();
            return START_NOT_STICKY;
        }

        if (ACTION_START.equals(action)) {
            String ip = intent.getStringExtra(EXTRA_IP);
            if (ip == null || ip.trim().isEmpty()) {
                Log.w(TAG, "启动推流缺少 IP");
                failStreaming("缺少电脑 IP");
                return START_NOT_STICKY;
            }
            ip = ip.trim();
            String name = intent.getStringExtra(EXTRA_NAME);
            if (name == null || name.trim().isEmpty()) name = ip;
            name = name.trim();
            int videoPort = intent.getIntExtra(EXTRA_VIDEO_PORT, Discovery.DEFAULT_VIDEO_PORT);
            if (videoPort <= 0 || videoPort > 65535) videoPort = Discovery.DEFAULT_VIDEO_PORT;
            session = intent.getIntExtra(EXTRA_SESSION, 0);

            if (streaming) {
                Log.i(TAG, "已在推流，先停止旧会话再启动新会话");
                stopStreaming(false);
            }

            if (!startForegroundCompat(name)) {
                failStreaming("无法启动前台服务，请检查相机 / 通知权限");
                return START_NOT_STICKY;
            }
            startStreaming(ip, name, videoPort);
            return START_NOT_STICKY;
        }

        // 没有上下文的重启（或未知 action）：不留僵尸服务
        Log.w(TAG, "收到未知/空 Intent，action=" + action);
        if (!streaming) stopSelf();
        return START_NOT_STICKY;
    }

    // ── 推流生命周期 ─────────────────────────────────────

    private boolean startForegroundCompat(String name) {
        try {
            Notification notif = buildNotification("WiFi 摄像头", "正在推流到 " + name + "…");
            if (Build.VERSION.SDK_INT >= 29) {
                startForeground(NOTIF_ID, notif, ServiceInfo.FOREGROUND_SERVICE_TYPE_CAMERA);
            } else {
                startForeground(NOTIF_ID, notif);
            }
            foregroundStarted = true;
            return true;
        } catch (Exception e) {
            Log.e(TAG, "startForeground 失败", e);
            return false;
        }
    }

    private void startStreaming(String ip, String name, int videoPort) {
        final int mySession = session;
        lastError = null;
        lastErrorSession = 0;
        targetIp = ip;
        targetName = name;
        targetVideoPort = videoPort;
        streaming = true;
        Log.i(TAG, "开始推流 → " + ip + ":" + videoPort + " (" + name + ")");

        // 1) HELLO：向电脑 47802 单播一次；尽力而为，不阻塞推流
        final String deviceName = currentDeviceName();
        Thread helloThread = new Thread(() -> Discovery.sendHello(ip, deviceName), "HelloSender");
        helloThread.setDaemon(true);
        helloThread.start();

        // 2) 视频 UDP 发送器
        try {
            sender = new UdpVideoSender(ip, videoPort);
            sender.start();
        } catch (Exception e) {
            Log.e(TAG, "UDP 初始化失败", e);
            failStreaming("网络初始化失败：" + e.getMessage());
            return;
        }
        final UdpVideoSender senderRef = sender;

        // 3) 相机采集 + MediaCodec 编码（SPS/PPS 修复在 CameraStreamer 内）
        streamer = new CameraStreamer(this,
                (data, ptsUs) -> {
                    UdpVideoSender s = senderRef;
                    if (s != null) s.sendFrame(data, 0, data.length, ptsUs);
                },
                message -> {
                    Log.e(TAG, "采集错误: " + message);
                    mainHandler.post(() -> {
                        if (streaming && session == mySession) {
                            failStreaming(message);
                        }
                    });
                });
        streamer.start(previewSurfaceRef);
        notifyState(true, mySession, name, ip);

        // 4) 状态统计线程（每 2 秒刷新通知与界面）
        statsThread = new Thread(() -> {
            while (streaming && session == mySession) {
                try {
                    Thread.sleep(2000);
                } catch (InterruptedException e) {
                    break;
                }
                if (!streaming || session != mySession) break;
                String text = senderRef.stats();
                updateNotification("推流中 → " + targetName, text + " · 保持亮屏");
                notifyStats(mySession, text);
            }
        }, "StatsThread");
        statsThread.setDaemon(true);
        statsThread.start();
    }

    /**
     * 停止推流并清理资源。
     *
     * @param userInitiated true 表示用户主动停止（清空 lastError 并通知界面回到扫描态）；
     *                      false 表示失败/销毁/被新会话替换（不额外发状态回调）。
     */
    private void stopStreaming(boolean userInitiated) {
        boolean wasStreaming = streaming;
        streaming = false;

        if (streamer != null) {
            try {
                streamer.stop();
            } catch (Exception e) {
                Log.w(TAG, "停止采集异常: " + e.getMessage());
            }
            streamer = null;
        }
        if (sender != null) {
            try {
                sender.stop();
            } catch (Exception ignored) {
            }
            sender = null;
        }
        if (statsThread != null) {
            statsThread.interrupt();
            statsThread = null;
        }
        if (userInitiated) {
            lastError = null;
            lastErrorSession = 0;
        }
        if (foregroundStarted) {
            try {
                stopForeground(true);
            } catch (Exception ignored) {
            }
            foregroundStarted = false;
        }
        if (userInitiated && wasStreaming) {
            notifyState(false, session, targetName, targetIp);
        }
    }

    /** 失败收尾：记录原因、清理资源、通知界面、停止服务。 */
    private void failStreaming(String message) {
        String reason = (message == null || message.trim().isEmpty()) ? "推流失败" : message.trim();
        Log.e(TAG, "推流失败: " + reason);
        lastError = reason;
        lastErrorSession = session;
        stopStreaming(false);
        notifyError(session, reason);
        stopSelf();
    }

    private static String currentDeviceName() {
        String model = Build.MODEL;
        if (model == null || model.trim().isEmpty()) model = "Android";
        return model.trim();
    }

    // ── 生命周期收尾 ─────────────────────────────────────

    @Override
    public void onTaskRemoved(Intent rootIntent) {
        Log.i(TAG, "任务被移除，停止推流");
        stopStreaming(false);
        stopSelf();
        super.onTaskRemoved(rootIntent);
    }

    @Override
    public void onDestroy() {
        if (instance == this) instance = null;
        stopStreaming(false);
        super.onDestroy();
    }

    // ── 回调 ─────────────────────────────────────────────

    private void notifyState(final boolean active, final int sess, final String name,
                             final String ip) {
        mainHandler.post(() -> {
            UiListener l = uiListener;
            if (l != null) l.onStreamState(active, sess, name, ip);
        });
    }

    private void notifyError(final int sess, final String message) {
        mainHandler.post(() -> {
            UiListener l = uiListener;
            if (l != null) l.onStreamError(sess, message);
        });
    }

    private void notifyStats(final int sess, final String stats) {
        mainHandler.post(() -> {
            UiListener l = uiListener;
            if (l != null) l.onStreamStats(sess, stats);
        });
    }

    // ── 通知 ─────────────────────────────────────────────

    private void createChannel() {
        if (Build.VERSION.SDK_INT >= 26) {
            NotificationChannel ch = new NotificationChannel(
                    CHANNEL_ID, "推流服务", NotificationManager.IMPORTANCE_LOW);
            ch.setDescription("保持摄像头在后台持续工作");
            ch.setShowBadge(false);
            ch.setLockscreenVisibility(Notification.VISIBILITY_PRIVATE);
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null) nm.createNotificationChannel(ch);
        }
    }

    private Notification buildNotification(String title, String text) {
        Intent openIntent = new Intent(this, MainActivity.class);
        openIntent.addFlags(Intent.FLAG_ACTIVITY_SINGLE_TOP | Intent.FLAG_ACTIVITY_CLEAR_TOP);
        PendingIntent pi = PendingIntent.getActivity(this, 0, openIntent,
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);

        PendingIntent stopPi = PendingIntent.getService(this, 1,
                new Intent(this, StreamingService.class).setAction(ACTION_STOP),
                PendingIntent.FLAG_IMMUTABLE | PendingIntent.FLAG_UPDATE_CURRENT);

        Notification.Builder b;
        if (Build.VERSION.SDK_INT >= 26) {
            b = new Notification.Builder(this, CHANNEL_ID);
        } else {
            b = new Notification.Builder(this);
        }
        return b.setContentTitle(title)
                .setContentText(text)
                .setSmallIcon(R.drawable.ic_stat_camera)
                .setOngoing(true)
                .setOnlyAlertOnce(true)
                .setShowWhen(false)
                .setCategory(Notification.CATEGORY_SERVICE)
                .setContentIntent(pi)
                .addAction(android.R.drawable.ic_menu_close_clear_cancel, "断开", stopPi)
                .build();
    }

    private void updateNotification(String title, String text) {
        if (!foregroundStarted) return;
        try {
            NotificationManager nm = getSystemService(NotificationManager.class);
            if (nm != null) nm.notify(NOTIF_ID, buildNotification(title, text));
        } catch (Exception ignored) {
        }
    }
}
