package com.wificam.bridge;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.Inet4Address;
import java.net.InetAddress;
import java.net.InetSocketAddress;
import java.net.InterfaceAddress;
import java.net.NetworkInterface;
import java.net.SocketException;
import java.net.SocketTimeoutException;
import java.nio.charset.StandardCharsets;
import java.security.SecureRandom;
import java.util.ArrayList;
import java.util.Enumeration;
import java.util.LinkedHashSet;
import java.util.List;
import java.util.Locale;
import java.util.Set;
import java.util.regex.Matcher;
import java.util.regex.Pattern;

/**
 * 设备发现（WBD2 协议，UDP 47802）。
 *
 * 协议（docs/PROTOCOL.md 第 2 节）：
 *   平板 → 广播：WBD2 DISCOVER <reqId>\n
 *   电脑 → 单播：WBD2 PC <reqId> <nameB64> <videoPort> <proto>\n
 *   平板 → 单播：WBD2 HELLO <nameB64>\n
 *
 * 实现要点：
 * - 每 1 秒广播一次 DISCOVER（同时发 255.255.255.255 和各网卡的广播地址），
 *   直到用户取消或最多 10 秒超时；期间发现的电脑会实时回调给界面（支持多台）；
 * - 扫描期间持续监听同一个 socket 的单播回复，按回复源 IP 去重；
 * - 严格校验 reqId / proto / 端口 / base64url，畸形消息直接忽略；
 * - 纯 Java 实现（不依赖 android.*），协议解析和广播逻辑可在 JVM 上自测。
 */
public class Discovery {

    /** 发现协议端口。 */
    public static final int DISCOVERY_PORT = 47802;
    /** 视频流默认端口。 */
    public static final int DEFAULT_VIDEO_PORT = 47800;
    /** 单次扫描最长时长。 */
    public static final int SCAN_TIMEOUT_MS = 10_000;
    /** DISCOVER 重发间隔。 */
    public static final int RETRY_INTERVAL_MS = 1_000;
    /** 当前协议版本。 */
    public static final String PROTO_VERSION = "2";

    private static final int MAX_MESSAGE_BYTES = 512;
    private static final int MAX_NAME_CHARS = 64;
    private static final String BROADCAST_ADDR = "255.255.255.255";

    /** WBD2 PC <reqId> <nameB64> <videoPort> <proto>，nameB64 允许为空。 */
    private static final Pattern PC_REPLY = Pattern.compile(
            "^WBD2 PC (\\S+) (\\S*) (\\d{1,5}) (\\S+)$");

    private static final SecureRandom RANDOM = new SecureRandom();

    /** 一台被发现（或手动指定）的电脑。 */
    public static final class Device {
        public final String ip;
        public final String name;
        public final int videoPort;

        public Device(String ip, String name, int videoPort) {
            this.ip = ip;
            this.name = name;
            this.videoPort = videoPort;
        }

        @Override
        public String toString() {
            return name + " (" + ip + ":" + videoPort + ")";
        }
    }

    /** 扫描回调。回调在扫描线程上触发，调用方需自行切回主线程。 */
    public interface Listener {
        /** 发现一台电脑（同一 IP 再次回复时也会回调，用于刷新名称）。 */
        void onDevice(Device device);

        /** 扫描自然结束（超时）。foundAny 表示本次扫描是否至少发现过一台电脑。 */
        void onScanFinished(boolean foundAny);
    }

    private final int discoveryPort;
    private final int scanTimeoutMs;
    private final int retryIntervalMs;

    private final Object lock = new Object();
    private volatile boolean scanning = false;
    private volatile long scanSeq = 0;
    private volatile String requestId;
    private volatile DatagramSocket scanSocket;
    private Thread scanThread;

    public Discovery() {
        this(DISCOVERY_PORT, SCAN_TIMEOUT_MS, RETRY_INTERVAL_MS);
    }

    /** 可配置端口/时长/重发间隔，供协议自测使用。 */
    Discovery(int discoveryPort, int scanTimeoutMs, int retryIntervalMs) {
        this.discoveryPort = discoveryPort;
        this.scanTimeoutMs = Math.max(200, scanTimeoutMs);
        this.retryIntervalMs = Math.max(50, retryIntervalMs);
    }

    /** 当前（或最近一次）扫描使用的 reqId。 */
    public String getRequestId() {
        return requestId;
    }

    public boolean isScanning() {
        return scanning;
    }

    /**
     * 开始扫描。会先停止上一次扫描；同一时刻只保留一个扫描线程。
     * 发现第一台电脑后停止继续广播，但继续监听回复直到超时或 {@link #stopScan()}。
     */
    public void startScan(Listener listener) {
        if (listener == null) throw new IllegalArgumentException("listener == null");
        stopScan();
        final long seq;
        final String reqId = newRequestId();
        synchronized (lock) {
            scanSeq++;
            seq = scanSeq;
            requestId = reqId;
            scanning = true;
        }
        Thread t = new Thread(() -> runScan(seq, reqId, listener), "WifiCamDiscovery");
        t.setDaemon(true);
        synchronized (lock) {
            scanThread = t;
        }
        t.start();
    }

    /** 停止扫描并关闭 socket；返回后不会再有新的回调进入（已投递的除外）。 */
    public void stopScan() {
        final Thread t;
        synchronized (lock) {
            scanning = false;
            scanSeq++;
            t = scanThread;
            scanThread = null;
        }
        DatagramSocket s = scanSocket;
        if (s != null) {
            try {
                s.close();
            } catch (Exception ignored) {
            }
        }
        if (t != null && t != Thread.currentThread()) {
            try {
                t.join(600);
            } catch (InterruptedException e) {
                Thread.currentThread().interrupt();
            }
        }
    }

    private boolean isCurrent(long seq) {
        return scanning && scanSeq == seq;
    }

    private void runScan(long seq, String reqId, Listener listener) {
        DatagramSocket sock = null;
        boolean finishedNaturally = false;
        boolean foundAny = false;
        try {
            sock = new DatagramSocket(null);
            sock.setReuseAddress(true);
            sock.bind(new InetSocketAddress(0));
            sock.setBroadcast(true);
            sock.setSoTimeout(150);
            scanSocket = sock;
            if (!isCurrent(seq)) return;

            final List<InetAddress> targets = collectBroadcastTargets();
            final byte[] discover = buildDiscover(reqId);
            final byte[] buf = new byte[MAX_MESSAGE_BYTES];
            final long deadline = System.currentTimeMillis() + scanTimeoutMs;
            long lastSend = -1L;

            while (isCurrent(seq)) {
                long now = System.currentTimeMillis();
                if (now >= deadline) {
                    finishedNaturally = true;
                    break;
                }
                // 扫描期间持续广播（支持发现多台电脑），用户点选后由 stopScan 结束
                if (lastSend < 0 || now - lastSend >= retryIntervalMs) {
                    sendToTargets(sock, discover, targets, discoveryPort);
                    lastSend = now;
                }
                try {
                    DatagramPacket packet = new DatagramPacket(buf, buf.length);
                    sock.receive(packet);
                    if (!isCurrent(seq)) break;
                    if (packet.getLength() <= 0 || packet.getLength() > MAX_MESSAGE_BYTES) continue;
                    InetAddress from = packet.getAddress();
                    if (from == null) continue;
                    String sourceIp = from.getHostAddress();
                    if (sourceIp == null || sourceIp.isEmpty()) continue;
                    String raw = new String(packet.getData(), packet.getOffset(),
                            packet.getLength(), StandardCharsets.UTF_8);
                    // 协议规定单行；这里仍按行切分，畸形/未知消息全部忽略
                    for (String line : raw.split("\\r?\\n")) {
                        Device device = parsePcReply(line, reqId, sourceIp);
                        if (device == null) continue;
                        foundAny = true;
                        if (!isCurrent(seq)) break;
                        try {
                            listener.onDevice(device);
                        } catch (RuntimeException ignored) {
                            // 回调异常不能拖垮扫描线程
                        }
                    }
                } catch (SocketTimeoutException e) {
                    // 正常：继续循环，到点重发 DISCOVER
                } catch (SocketException e) {
                    // socket 被 stopScan 关闭，或本机网络异常
                    if (isCurrent(seq)) finishedNaturally = true;
                    break;
                } catch (Exception e) {
                    // 单个坏包不应中断扫描
                    if (!isCurrent(seq)) break;
                }
            }
        } catch (Exception e) {
            // socket 创建失败（例如端口/网络异常）：按未找到处理
            if (isCurrent(seq)) finishedNaturally = true;
        } finally {
            if (sock != null) {
                try {
                    sock.close();
                } catch (Exception ignored) {
                }
            }
            boolean notifyFinish = false;
            synchronized (lock) {
                if (scanSocket == sock) scanSocket = null;
                if (isCurrent(seq)) {
                    if (finishedNaturally) notifyFinish = true;
                    scanning = false;
                }
            }
            if (notifyFinish) {
                try {
                    listener.onScanFinished(foundAny);
                } catch (RuntimeException ignored) {
                }
            }
        }
    }

    /**
     * 解析一条 PC 回复。不是合法 / 不匹配当前扫描的回复返回 null。
     *
     * @param line          一条消息（可带首尾空白/换行）
     * @param expectedReqId 当前扫描的 reqId
     * @param sourceIp      回复包的源 IP（去重与推流目标都用它，不信任报文内容）
     */
    static Device parsePcReply(String line, String expectedReqId, String sourceIp) {
        if (line == null || expectedReqId == null || sourceIp == null) return null;
        String s = line.trim();
        if (s.isEmpty() || s.length() > MAX_MESSAGE_BYTES) return null;
        Matcher m = PC_REPLY.matcher(s);
        if (!m.matches()) return null;
        if (!expectedReqId.equals(m.group(1))) return null;
        if (!PROTO_VERSION.equals(m.group(4))) return null;
        int port;
        try {
            port = Integer.parseInt(m.group(3));
        } catch (NumberFormatException e) {
            return null;
        }
        if (port <= 0 || port > 65535) return null;
        String name = decodeName(m.group(2));
        if (name == null) return null;
        name = name.trim().replaceAll("[\\p{Cntrl}]+", " ");
        if (name.length() > MAX_NAME_CHARS) name = name.substring(0, MAX_NAME_CHARS);
        if (name.isEmpty()) name = "电脑 " + sourceIp;
        return new Device(sourceIp, name, port);
    }

    /** 8 位小写十六进制随机串。 */
    static String newRequestId() {
        return String.format(Locale.ROOT, "%08x", RANDOM.nextInt());
    }

    /** 平板 → 广播：WBD2 DISCOVER <reqId>\n */
    static byte[] buildDiscover(String reqId) {
        return ("WBD2 DISCOVER " + reqId + "\n").getBytes(StandardCharsets.UTF_8);
    }

    /** 平板 → 单播：WBD2 HELLO <nameB64>\n */
    static byte[] buildHello(String deviceName) {
        return ("WBD2 HELLO " + encodeName(deviceName) + "\n").getBytes(StandardCharsets.UTF_8);
    }

    /** 名称 → base64url（无填充）的 UTF-8 字节。 */
    public static String encodeName(String name) {
        if (name == null) name = "";
        return java.util.Base64.getUrlEncoder().withoutPadding()
                .encodeToString(name.getBytes(StandardCharsets.UTF_8));
    }

    /** base64url（兼容带填充/标准字母表）→ 名称；无法解码返回 null。 */
    static String decodeName(String b64) {
        if (b64 == null) return null;
        String s = b64.trim();
        if (s.isEmpty()) return "";
        try {
            return new String(java.util.Base64.getUrlDecoder().decode(s), StandardCharsets.UTF_8);
        } catch (IllegalArgumentException e) {
            try {
                String normalized = s.replace('+', '-').replace('/', '_');
                return new String(java.util.Base64.getUrlDecoder().decode(normalized),
                        StandardCharsets.UTF_8);
            } catch (IllegalArgumentException e2) {
                return null;
            }
        }
    }

    /**
     * 向指定电脑单播一次 HELLO（尽力而为，失败静默忽略）。
     *
     * @param ip         电脑 IP
     * @param deviceName 平板名称（UTF-8，内部做 base64url 编码）
     */
    public static void sendHello(String ip, String deviceName) {
        sendHello(ip, deviceName, DISCOVERY_PORT);
    }

    static void sendHello(String ip, String deviceName, int port) {
        if (ip == null || ip.trim().isEmpty()) return;
        try {
            byte[] payload = buildHello(deviceName);
            InetAddress addr = InetAddress.getByName(ip.trim());
            try (DatagramSocket socket = new DatagramSocket()) {
                socket.send(new DatagramPacket(payload, payload.length, addr, port));
            }
        } catch (Exception ignored) {
            // HELLO 丢失不影响推流；电脑端仅凭视频来源 IP 也能工作
        }
    }

    /** 广播目标：255.255.255.255 + 各在线非回环网卡的 IPv4 广播地址（去重）。 */
    static List<InetAddress> collectBroadcastTargets() {
        LinkedHashSet<InetAddress> set = new LinkedHashSet<>();
        try {
            set.add(InetAddress.getByName(BROADCAST_ADDR));
        } catch (Exception ignored) {
        }
        try {
            Enumeration<NetworkInterface> nis = NetworkInterface.getNetworkInterfaces();
            if (nis != null) {
                while (nis.hasMoreElements()) {
                    NetworkInterface ni = nis.nextElement();
                    try {
                        if (!ni.isUp() || ni.isLoopback()) continue;
                        for (InterfaceAddress ia : ni.getInterfaceAddresses()) {
                            InetAddress broadcast = ia.getBroadcast();
                            if (broadcast instanceof Inet4Address) {
                                set.add(broadcast);
                            }
                        }
                    } catch (Exception ignored) {
                        // 单个网卡枚举失败不影响其他网卡
                    }
                }
            }
        } catch (Exception ignored) {
        }
        return new ArrayList<>(set);
    }

    private static void sendToTargets(DatagramSocket sock, byte[] data,
                                      List<InetAddress> targets, int port) {
        for (InetAddress target : targets) {
            try {
                sock.send(new DatagramPacket(data, data.length, target, port));
            } catch (Exception ignored) {
                // 某个网卡的广播地址可能不可达，继续尝试其他地址
            }
        }
    }
}
