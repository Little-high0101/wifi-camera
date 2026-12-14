package com.wificam.bridge;

import android.annotation.SuppressLint;
import android.content.Context;
import android.hardware.camera2.CameraCaptureSession;
import android.hardware.camera2.CameraCharacteristics;
import android.hardware.camera2.CameraDevice;
import android.hardware.camera2.CameraManager;
import android.hardware.camera2.CaptureRequest;
import android.hardware.camera2.CaptureFailure;
import android.hardware.camera2.TotalCaptureResult;
import android.media.MediaCodec;
import android.media.MediaCodecInfo;
import android.media.MediaFormat;
import android.os.Handler;
import android.os.HandlerThread;
import android.util.Log;
import android.util.Range;
import android.view.Surface;

import java.io.ByteArrayOutputStream;
import java.util.ArrayList;
import java.util.List;

/**
 * Camera2 采集 + MediaCodec 硬编码 H.264（Surface 零拷贝）。
 *
 * 关键点：
 * 1. 用 createInputSurface() 让摄像头画面直接进编码器 GPU 通道，
 *    不经过 CPU 拷贝，1080p30 CPU 占用很低。
 * 2. 输出转成 Annex-B（00 00 00 01 起始码），接收端通用。
 * 3. 鸿蒙 4.2 对 Camera2 支持良好。
 */
public class CameraStreamer {

    private static final String TAG = "CameraStreamer";

    public static final int WIDTH = 1280;
    public static final int HEIGHT = 720;
    public static final int FPS = 30;
    public static final int BITRATE = 3_000_000;
    public static final int IFRAME_INTERVAL = 2;
    public static final String MIME = MediaFormat.MIMETYPE_VIDEO_AVC;

    public interface FrameCallback {
        void onFrame(byte[] data, long ptsUs);
    }

    public interface ErrorCallback {
        void onError(String message);
    }

    private final Context context;
    private final FrameCallback onFrame;
    private final ErrorCallback onError;

    private CameraDevice cameraDevice;
    private CameraCaptureSession captureSession;
    private MediaCodec encoder;
    private Surface inputSurface;
    private HandlerThread encodeThread;
    private Handler encodeHandler;
    private HandlerThread cameraThread;
    private volatile Handler cameraHandler;
    private volatile Surface previewSurface;
    /** 采集会话代次：重建预览会话后，旧会话的迟到回调不再报错/覆盖。仅在相机线程访问。 */
    private int sessionGen = 0;

    private volatile boolean running = false;
    private boolean useFrontCamera = true;

    /** 按设备能力选择，避免请求不支持的 AF/FPS 组合导致采集被拒绝、静默 0 帧。 */
    private int chosenAfMode = CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO;
    private Range<Integer> chosenFpsRange = new Range<>(FPS, FPS);
    /** 连续采集失败计数（仅相机线程访问）。 */
    private int captureFailStreak = 0;

    /**
     * 保存 MediaCodec 的 codec-config（SPS/PPS）。
     *
     * 关键：MediaCodec 只在流最开始发一次 codec-config，之后每个 IDR 帧都不带 SPS/PPS。
     * 接收端如果中途加入（或丢了最开始那个包），就永远无法解码。
     * 所以要在每个关键帧前手动补上 SPS/PPS —— 这是流式传输的标准做法。
     */
    private volatile byte[] spsPpsConfig = null;

    public CameraStreamer(Context ctx, FrameCallback frameCb, ErrorCallback errCb) {
        this.context = ctx;
        this.onFrame = frameCb;
        this.onError = errCb;
    }

    @SuppressLint("MissingPermission")
    public void start(Surface preview) {
        if (running) return;
        running = true;
        this.previewSurface = preview;
        try {
            setupEncoder();
            openCamera(useFrontCamera);
        } catch (Exception e) {
            running = false;
            Log.e(TAG, "启动失败", e);
            onError.onError("启动失败: " + e.getMessage());
        }
    }

    public void stop() {
        running = false;
        try {
            if (captureSession != null) {
                captureSession.stopRepeating();
                captureSession.close();
            }
        } catch (Exception ignored) {
        }
        captureSession = null;

        try {
            if (cameraDevice != null) cameraDevice.close();
        } catch (Exception ignored) {
        }
        cameraDevice = null;

        if (cameraThread != null) {
            cameraThread.quitSafely();
            cameraThread = null;
        }
        cameraHandler = null;

        try {
            if (encoder != null) {
                encoder.stop();
                encoder.release();
            }
        } catch (Exception ignored) {
        }
        encoder = null;

        try {
            if (inputSurface != null) inputSurface.release();
        } catch (Exception ignored) {
        }
        inputSurface = null;

        if (encodeThread != null) {
            encodeThread.quitSafely();
            encodeThread = null;
            encodeHandler = null;
        }
    }

    // ── 编码器 ───────────────────────────────────────
    private void setupEncoder() throws Exception {
        MediaFormat format = MediaFormat.createVideoFormat(MIME, WIDTH, HEIGHT);
        format.setInteger(MediaFormat.KEY_COLOR_FORMAT,
                MediaCodecInfo.CodecCapabilities.COLOR_FormatSurface);
        format.setInteger(MediaFormat.KEY_BIT_RATE, BITRATE);
        format.setInteger(MediaFormat.KEY_FRAME_RATE, FPS);
        format.setInteger(MediaFormat.KEY_I_FRAME_INTERVAL, IFRAME_INTERVAL);
        format.setInteger(MediaFormat.KEY_BITRATE_MODE,
                MediaCodecInfo.EncoderCapabilities.BITRATE_MODE_VBR);
        format.setInteger(MediaFormat.KEY_PRIORITY, 0); // realtime

        MediaCodec codec = MediaCodec.createEncoderByType(MIME);
        codec.configure(format, null, null, MediaCodec.CONFIGURE_FLAG_ENCODE);
        inputSurface = codec.createInputSurface();
        codec.start();
        encoder = codec;

        encodeThread = new HandlerThread("EncoderLoop");
        encodeThread.start();
        encodeHandler = new Handler(encodeThread.getLooper());
        encodeHandler.post(this::drainEncoder);
    }

    private void drainEncoder() {
        MediaCodec codec = encoder;
        if (codec == null) return;
        MediaCodec.BufferInfo info = new MediaCodec.BufferInfo();

        while (running) {
            try {
                int outIdx = codec.dequeueOutputBuffer(info, 10_000);
                if (outIdx >= 0) {
                    java.nio.ByteBuffer outBuf = codec.getOutputBuffer(outIdx);
                    if (outBuf != null && info.size > 0) {
                        outBuf.position(info.offset);
                        outBuf.limit(info.offset + info.size);
                        byte[] data = new byte[info.size];
                        outBuf.get(data);

                        byte[] annexB = isAnnexB(data) ? data : avccToAnnexB(data);
                        if (annexB != null && annexB.length > 0) {
                            boolean isConfig =
                                    (info.flags & MediaCodec.BUFFER_FLAG_CODEC_CONFIG) != 0;
                            boolean isKey =
                                    (info.flags & MediaCodec.BUFFER_FLAG_KEY_FRAME) != 0;

                            if (isConfig) {
                                // 记住 SPS/PPS，供后续关键帧复用
                                spsPpsConfig = annexB;
                                Log.i(TAG, "已缓存 SPS/PPS: " + annexB.length + " 字节");
                                onFrame.onFrame(annexB, info.presentationTimeUs);
                            } else if (isKey) {
                                byte[] out = annexB;
                                // 兼容：某些设备把 SPS/PPS 混在关键帧里而不单独发 codec-config
                                if (spsPpsConfig == null
                                        && (containsSps(annexB) || containsPps(annexB))) {
                                    byte[] extracted = extractParameterSets(annexB);
                                    if (extracted != null) {
                                        spsPpsConfig = extracted;
                                        Log.i(TAG, "从关键帧提取 SPS/PPS: "
                                                + extracted.length + " 字节");
                                    }
                                }
                                // 关键帧若未同时带 SPS 和 PPS，则前面补上缓存
                                // （只带 SPS 的关键帧若不补 PPS，接收端会永久无法解码）
                                if ((!containsSps(annexB) || !containsPps(annexB))
                                        && spsPpsConfig != null) {
                                    out = new byte[spsPpsConfig.length + annexB.length];
                                    System.arraycopy(spsPpsConfig, 0, out, 0,
                                            spsPpsConfig.length);
                                    System.arraycopy(annexB, 0, out,
                                            spsPpsConfig.length, annexB.length);
                                }
                                onFrame.onFrame(out, info.presentationTimeUs);
                            } else {
                                onFrame.onFrame(annexB, info.presentationTimeUs);
                            }
                        }
                    }
                    codec.releaseOutputBuffer(outIdx, false);
                    if ((info.flags & MediaCodec.BUFFER_FLAG_END_OF_STREAM) != 0) break;
                } else if (outIdx == MediaCodec.INFO_OUTPUT_FORMAT_CHANGED) {
                    Log.i(TAG, "编码格式: " + codec.getOutputFormat());
                }
            } catch (IllegalStateException e) {
                Log.e(TAG, "drain 异常", e);
                break;
            }
        }
    }

    /**
     * 判断编码器输出是否为 Annex-B（而不是 AVCC 长度前缀）。
     *
     * 以 00 00 00 01 开头 → Annex-B。
     * 以 00 00 01 开头有歧义：也可能是 AVCC 的 NAL 长度 256..511（00 00 01 xx）。
     * 此时若按 AVCC 能完整消费整段数据，则判定为 AVCC，否则按 Annex-B 处理。
     */
    private boolean isAnnexB(byte[] d) {
        int n = d.length;
        if (n < 5) return false;
        if (d[0] == 0 && d[1] == 0 && d[2] == 0 && d[3] == 1) return true;
        if (d[0] == 0 && d[1] == 0 && d[2] == 1) {
            return !isCompleteAvcc(d);
        }
        return false;
    }

    /** 整段数据能否按 AVCC（4 字节长度前缀）完整解析。 */
    private boolean isCompleteAvcc(byte[] d) {
        int i = 0;
        int n = d.length;
        int count = 0;
        while (i + 4 <= n) {
            int len = ((d[i] & 0xFF) << 24) | ((d[i + 1] & 0xFF) << 16)
                    | ((d[i + 2] & 0xFF) << 8) | (d[i + 3] & 0xFF);
            if (len <= 0 || i + 4 + len > n) return false;
            i += 4 + len;
            count++;
        }
        return count > 0 && i == n;
    }

    /** 判断 Annex-B 数据中是否含指定 NAL 类型。 */
    private boolean containsNal(byte[] d, int type) {
        int i = 0;
        int n = d.length;
        while (i < n - 4) {
            if (d[i] == 0 && d[i + 1] == 0) {
                int hdrPos;
                if (d[i + 2] == 1) {
                    hdrPos = i + 3;
                } else if (d[i + 2] == 0 && d[i + 3] == 1) {
                    hdrPos = i + 4;
                } else {
                    i++;
                    continue;
                }
                if (hdrPos < n && (d[hdrPos] & 0x1F) == type) return true;
                i = hdrPos + 1;
            } else {
                i++;
            }
        }
        return false;
    }

    private boolean containsSps(byte[] d) {
        return containsNal(d, 7);
    }

    private boolean containsPps(byte[] d) {
        return containsNal(d, 8);
    }

    /**
     * 从 Annex-B 数据中抽取所有 SPS(type 7) / PPS(type 8) NAL，
     * 拼成一段只含参数集的 Annex-B 数据。找不到返回 null。
     */
    private byte[] extractParameterSets(byte[] d) {
        ByteArrayOutputStream out = new ByteArrayOutputStream(64);
        int n = d.length;
        int i = 0;
        // 先收集所有 NAL 的起止
        java.util.List<int[]> nals = new java.util.ArrayList<>();
        while (i < n - 3) {
            if (d[i] == 0 && d[i + 1] == 0) {
                int sc, hdrPos;
                if (d[i + 2] == 1) {
                    sc = 3;
                    hdrPos = i + 3;
                } else if (d[i + 2] == 0 && i + 3 < n && d[i + 3] == 1) {
                    sc = 4;
                    hdrPos = i + 4;
                } else {
                    i++;
                    continue;
                }
                nals.add(new int[]{i, hdrPos});
                i = hdrPos + 1;
            } else {
                i++;
            }
        }
        for (int k = 0; k < nals.size(); k++) {
            int startPos = nals.get(k)[0];
            int hdrPos = nals.get(k)[1];
            int endPos = (k + 1 < nals.size()) ? nals.get(k + 1)[0] : n;
            int type = d[hdrPos] & 0x1F;
            if (type == 7 || type == 8) {
                out.write(d, startPos, endPos - startPos);
            }
        }
        byte[] r = out.toByteArray();
        return r.length > 0 ? r : null;
    }

    /** 请求编码器立刻产出一个关键帧（开始推流时用，避免等 2 秒）。 */
    public void requestSyncFrame() {
        MediaCodec codec = encoder;
        if (codec == null) return;
        try {
            android.os.Bundle params = new android.os.Bundle();
            params.putInt(MediaCodec.PARAMETER_KEY_REQUEST_SYNC_FRAME, 0);
            codec.setParameters(params);
            Log.i(TAG, "已请求同步帧");
        } catch (Exception e) {
            Log.w(TAG, "请求同步帧失败（不影响功能）: " + e.getMessage());
        }
    }

    /** AVCC [4字节长度][NAL]… → Annex-B [00 00 00 01][NAL]… */
    private byte[] avccToAnnexB(byte[] d) {
        ByteArrayOutputStream out = new ByteArrayOutputStream(d.length + 64);
        byte[] startCode = {0, 0, 0, 1};
        int i = 0;
        while (i + 4 <= d.length) {
            int len = ((d[i] & 0xFF) << 24) | ((d[i + 1] & 0xFF) << 16)
                    | ((d[i + 2] & 0xFF) << 8) | (d[i + 3] & 0xFF);
            i += 4;
            if (len <= 0 || i + len > d.length) break;
            out.write(startCode, 0, 4);
            out.write(d, i, len);
            i += len;
        }
        byte[] r = out.toByteArray();
        return r.length > 0 ? r : null;
    }

    // ── 相机能力回退 ──────────────────────────────────
    /** 选择设备支持的对焦模式：优先连续视频，其次连续拍照/AUTO/OFF。 */
    private static int pickAfMode(CameraCharacteristics ch) {
        if (ch == null) return CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO;
        int[] modes = ch.get(CameraCharacteristics.CONTROL_AF_AVAILABLE_MODES);
        if (modes == null || modes.length == 0) return CaptureRequest.CONTROL_AF_MODE_OFF;
        int[] prefs = {
                CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_VIDEO,
                CaptureRequest.CONTROL_AF_MODE_CONTINUOUS_PICTURE,
                CaptureRequest.CONTROL_AF_MODE_AUTO,
                CaptureRequest.CONTROL_AF_MODE_OFF,
        };
        for (int p : prefs) {
            for (int m : modes) {
                if (m == p) return p;
            }
        }
        return CaptureRequest.CONTROL_AF_MODE_OFF;
    }

    /** 选择包含 30fps 的 AE 帧率范围；优先上限最小（贴近 30）、下限更高（更稳）的范围。 */
    @SuppressWarnings("unchecked")
    private static Range<Integer> pickFpsRange(CameraCharacteristics ch) {
        Range<Integer> fallback = new Range<>(FPS, FPS);
        if (ch == null) return fallback;
        Range<Integer>[] ranges = (Range<Integer>[]) ch.get(
                CameraCharacteristics.CONTROL_AE_AVAILABLE_TARGET_FPS_RANGES);
        if (ranges == null || ranges.length == 0) return fallback;
        Range<Integer> best = null;
        for (Range<Integer> r : ranges) {
            if (r.getLower() <= FPS && r.getUpper() >= FPS) {
                if (best == null) {
                    best = r;
                } else if (r.getUpper() < best.getUpper()) {
                    best = r;
                } else if (r.getUpper().equals(best.getUpper())
                        && r.getLower() > best.getLower()) {
                    best = r;
                }
            }
        }
        if (best != null) return best;
        // 没有覆盖 30fps 的范围：选上限最大的，尽量接近 30fps
        best = ranges[0];
        for (Range<Integer> r : ranges) {
            if (r.getUpper() > best.getUpper()) best = r;
        }
        return best;
    }

    // ── 摄像头 ───────────────────────────────────────
    @SuppressLint("MissingPermission")
    private void openCamera(boolean front) {
        CameraManager mgr = (CameraManager) context.getSystemService(Context.CAMERA_SERVICE);
        if (mgr == null) {
            onError.onError("无法获取 CameraManager");
            return;
        }
        int facing = front ? CameraCharacteristics.LENS_FACING_FRONT
                : CameraCharacteristics.LENS_FACING_BACK;

        String cameraId = null;
        CameraCharacteristics chosenCh = null;
        try {
            String[] ids = mgr.getCameraIdList();
            for (String id : ids) {
                CameraCharacteristics ch = mgr.getCameraCharacteristics(id);
                Integer f = ch.get(CameraCharacteristics.LENS_FACING);
                if (f != null && f == facing) {
                    cameraId = id;
                    chosenCh = ch;
                    break;
                }
            }
            if (cameraId == null && ids.length > 0) {
                cameraId = ids[0];
                chosenCh = mgr.getCameraCharacteristics(cameraId);
            }
        } catch (Exception e) {
            onError.onError("枚举摄像头失败: " + e.getMessage());
            return;
        }
        if (cameraId == null) {
            onError.onError("没有可用摄像头");
            return;
        }
        // 按设备能力选择 AF 模式与 FPS 范围，避免请求不支持的组合（否则设备拒绝请求、静默 0 帧）
        chosenAfMode = pickAfMode(chosenCh);
        chosenFpsRange = pickFpsRange(chosenCh);
        Log.i(TAG, "相机 " + cameraId + " AF=" + chosenAfMode + " FPS=" + chosenFpsRange);

        HandlerThread thread = new HandlerThread("CameraThread");
        thread.start();
        cameraThread = thread;
        Handler handler = new Handler(thread.getLooper());
        cameraHandler = handler;

        try {
            mgr.openCamera(cameraId, new CameraDevice.StateCallback() {
                @Override
                public void onOpened(CameraDevice device) {
                    if (!running) {
                        // 打开过程中已被取消/停止：立即释放，避免摄像头被本进程占死
                        try {
                            device.close();
                        } catch (Exception ignored) {
                        }
                        return;
                    }
                    cameraDevice = device;
                    createSession(device, handler);
                }

                @Override
                public void onDisconnected(CameraDevice device) {
                    Log.w(TAG, "摄像头断开");
                    device.close();
                    cameraDevice = null;
                    if (running) onError.onError("摄像头被占用或已断开");
                }

                @Override
                public void onError(CameraDevice device, int error) {
                    Log.e(TAG, "摄像头错误 " + error);
                    device.close();
                    cameraDevice = null;
                    onError.onError("摄像头错误代码 " + error);
                }
            }, handler);
        } catch (Exception e) {
            onError.onError("openCamera 异常: " + e.getMessage());
        }
    }

    @SuppressWarnings("deprecation")
    private void createSession(CameraDevice device, Handler handler) {
        final Surface surface = inputSurface;
        if (surface == null) {
            onError.onError("编码器输入 Surface 未就绪");
            return;
        }
        final int gen = ++sessionGen;

        List<Surface> targets = new ArrayList<>();
        targets.add(surface);
        if (previewSurface != null && previewSurface.isValid()) {
            targets.add(previewSurface);
        }

        try {
            device.createCaptureSession(targets, new CameraCaptureSession.StateCallback() {
                @Override
                public void onConfigured(CameraCaptureSession session) {
                    if (!running || gen != sessionGen) {
                        try {
                            session.close();
                        } catch (Exception ignored) {
                        }
                        return;
                    }
                    captureSession = session;
                    try {
                        CaptureRequest.Builder req =
                                device.createCaptureRequest(CameraDevice.TEMPLATE_RECORD);
                        for (Surface t : targets) req.addTarget(t);
                        req.set(CaptureRequest.CONTROL_AE_TARGET_FPS_RANGE, chosenFpsRange);
                        req.set(CaptureRequest.CONTROL_AF_MODE, chosenAfMode);
                        req.set(CaptureRequest.CONTROL_AE_MODE,
                                CaptureRequest.CONTROL_AE_MODE_ON);
                        session.setRepeatingRequest(req.build(),
                                new CameraCaptureSession.CaptureCallback() {
                                    @Override
                                    public void onCaptureCompleted(CameraCaptureSession s,
                                            CaptureRequest r, TotalCaptureResult result) {
                                        captureFailStreak = 0;
                                    }

                                    @Override
                                    public void onCaptureFailed(CameraCaptureSession s,
                                            CaptureRequest r, CaptureFailure failure) {
                                        if (gen != sessionGen) return;
                                        captureFailStreak++;
                                        if (captureFailStreak == 1
                                                || captureFailStreak % 30 == 0) {
                                            Log.w(TAG, "采集请求失败（连续 "
                                                    + captureFailStreak + " 次）");
                                        }
                                        if (captureFailStreak == 30 && running) {
                                            onError.onError("相机采集持续失败，请断开后重试");
                                        }
                                    }
                                }, handler);
                        Log.i(TAG, "采集会话已启动 " + WIDTH + "x" + HEIGHT + "@" + FPS);
                        // 立刻要一个关键帧，让接收端马上能解码
                        requestSyncFrame();
                    } catch (Exception e) {
                        onError.onError("启动预览失败: " + e.getMessage());
                    }
                }

                @Override
                public void onConfigureFailed(CameraCaptureSession session) {
                    if (gen != sessionGen) return;
                    if (running) onError.onError("创建采集会话失败");
                }
            }, handler);
        } catch (Exception e) {
            onError.onError("createCaptureSession 异常: " + e.getMessage());
        }
    }

    /**
     * 预览 Surface 重建（例如 App 从后台回到前台、SurfaceView 重新创建）时，
     * 在不重启编码器、不中断推流的前提下重建采集会话并挂上新预览。
     *
     * 视频链路不受影响：编码器输入 Surface 不变，帧号继续递增；重建后会立即请求一个
     * 关键帧。首次启动前 / 停止后调用为空操作。
     */
    public void updatePreviewSurface(Surface preview) {
        // preview 允许为 null：表示摘掉预览、只保留编码输入（App 切后台时用）
        previewSurface = preview;
        final Handler handler = cameraHandler;
        final CameraDevice device = cameraDevice;
        if (!running || handler == null || device == null) return;
        handler.post(() -> {
            if (!running) return;
            CameraDevice dev = cameraDevice;
            if (dev == null) return;
            try {
                CameraCaptureSession old = captureSession;
                if (old != null) {
                    try {
                        old.stopRepeating();
                    } catch (Exception ignored) {
                    }
                    try {
                        old.close();
                    } catch (Exception ignored) {
                    }
                    captureSession = null;
                }
                createSession(dev, handler);
            } catch (Exception e) {
                Log.w(TAG, "重建预览会话失败: " + e.getMessage());
            }
        });
    }
}
