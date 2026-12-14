package com.wificam.bridge;

import java.net.DatagramPacket;
import java.net.DatagramSocket;
import java.net.InetAddress;
import java.nio.ByteBuffer;
import java.nio.ByteOrder;
import java.util.Locale;

/**
 * UDP 视频分片发送器。
 *
 * 协议（与笔记本端 wifi_bridge_pc.py 一致）：
 *   偏移  长度     字段
 *   0     4       MAGIC "WBR1"
 *   4     4       frameNo      uint32 LE
 *   8     2       chunkIdx     uint16 LE
 *   10    2       chunkTotal   uint16 LE
 *   12    8       timestamp    double LE (Unix epoch 秒)
 *   20    N       payload
 *
 * 设计要点：
 * - 单包有效载荷 ≤1200 字节，避免 IP 层再分片
 * - 不做重传：实时视频宁可丢帧也不要延迟堆积
 * - 复用同一缓冲，减少 GC
 */
public class UdpVideoSender {

    private static final byte[] MAGIC = {0x57, 0x42, 0x52, 0x31}; // "WBR1"
    private static final int HEADER_LEN = 20;
    private static final int SOCKET_BUFFER = 2 * 1024 * 1024;

    private final String targetHost;
    private final int targetPort;
    private final int chunkSize;

    private volatile boolean running = false;
    private DatagramSocket socket;
    private InetAddress targetAddr;
    private long frameNo = 0;

    private volatile long packetsSent = 0;
    private volatile long bytesSent = 0;
    private volatile long framesSent = 0;

    public UdpVideoSender(String host, int port) {
        this(host, port, 1200);
    }

    public UdpVideoSender(String host, int port, int chunk) {
        this.targetHost = host;
        this.targetPort = port;
        this.chunkSize = chunk;
    }

    public void start() throws Exception {
        if (running) return;
        targetAddr = InetAddress.getByName(targetHost);
        socket = new DatagramSocket();
        socket.setSendBufferSize(SOCKET_BUFFER);
        running = true;
    }

    public void stop() {
        running = false;
        if (socket != null) {
            try {
                socket.close();
            } catch (Exception ignored) {
            }
            socket = null;
        }
    }

    public boolean isRunning() {
        return running;
    }

    /**
     * 发送一帧（一个 H.264 访问单元）。
     *
     * @param data   帧数据
     * @param offset 起始偏移
     * @param length 有效长度
     * @param ptsUs  时间戳（微秒）
     */
    public void sendFrame(byte[] data, int offset, int length, long ptsUs) {
        DatagramSocket sock = socket;
        InetAddress addr = targetAddr;
        if (!running || sock == null || addr == null || length <= 0) return;

        int total = (length + chunkSize - 1) / chunkSize;
        if (total > 0xFFFF) return;

        double now = System.currentTimeMillis() / 1000.0;  // 协议要求 Unix 秒（诊断用）

        ByteBuffer header = ByteBuffer.allocate(HEADER_LEN).order(ByteOrder.LITTLE_ENDIAN);
        header.put(MAGIC);
        header.putInt((int) frameNo);
        header.putShort((short) 0);
        header.putShort((short) total);
        header.putDouble(now);
        byte[] headerBytes = header.array();

        byte[] packetBuf = new byte[HEADER_LEN + chunkSize];
        System.arraycopy(headerBytes, 0, packetBuf, 0, HEADER_LEN);

        for (int idx = 0; idx < total; idx++) {
            int start = offset + idx * chunkSize;
            int len = Math.min(chunkSize, length - idx * chunkSize);
            packetBuf[8] = (byte) (idx & 0xFF);
            packetBuf[9] = (byte) ((idx >>> 8) & 0xFF);
            System.arraycopy(data, start, packetBuf, HEADER_LEN, len);
            try {
                sock.send(new DatagramPacket(packetBuf, HEADER_LEN + len, addr, targetPort));
                packetsSent++;
                bytesSent += (HEADER_LEN + len);
            } catch (Exception e) {
                return; // 网络瞬断，下一帧继续
            }
        }
        frameNo++;
        framesSent++;
    }

    public String stats() {
        double mb = bytesSent / 1024.0 / 1024.0;
        return String.format(Locale.ROOT, "已发送 %d 帧 · %.1f MB", framesSent, mb);
    }
}
