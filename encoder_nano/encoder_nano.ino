/*
 * 测距轮编码器 -> 串口输出 (v3: x4 正交解码)
 *
 * 编码器: MBL3806-AB-500-24C-2M  (500线, NPN开集, 5-24V)
 * 接线:   红->5V  黑->GND  绿->D2(A)  白->D3(B)
 *
 * 为什么用 x4 状态机:
 *   v2 只在 A 上升沿计数、用 B 电平判方向。车轮小幅前后摆动时
 *   (AB: 00->10->00->10) 会累计出 -2，回原位却不为 0。
 *   x4 查表解码对非法转移天然免疫。
 *
 * 每转计数 = 500 线 x 4 = 2000
 * 每计数距离 = 565.5 mm / 2000 = 0.28275 mm
 *
 * 输出: "pulses,mm\r\n"  (pulses 为 x1 等效值 = x4计数/4, 兼容旧软件)
 */

const uint8_t PIN_A = 2;
const uint8_t PIN_B = 3;

const float MM_PER_COUNT = 565.5f / 2000.0f;   // 0.28275 mm

volatile long  g_counts = 0;        // x4 计数
volatile uint8_t g_prev = 0;        // 上一次 AB 状态

// 合法转移表: 索引 = (prev << 2) | now, 值 = -1 / 0 / +1
const int8_t QTAB[16] = {
   0, -1, +1,  0,
  +1,  0,  0, -1,
  -1,  0,  0, +1,
   0, +1, -1,  0
};

void isrAB() {
  uint8_t a = (PIND & (1 << 2)) ? 1 : 0;   // D2 = PD2
  uint8_t b = (PIND & (1 << 3)) ? 1 : 0;   // D3 = PD3
  uint8_t now = (a << 1) | b;
  if (now == g_prev) return;
  g_counts += QTAB[(g_prev << 2) | now];
  g_prev = now;
}

void setup() {
  pinMode(PIN_A, INPUT_PULLUP);
  pinMode(PIN_B, INPUT_PULLUP);
  Serial.begin(115200);
  delay(100);

  uint8_t a = (PIND & (1 << 2)) ? 1 : 0;
  uint8_t b = (PIND & (1 << 3)) ? 1 : 0;
  g_prev = (a << 1) | b;

  attachInterrupt(digitalPinToInterrupt(PIN_A), isrAB, CHANGE);
  attachInterrupt(digitalPinToInterrupt(PIN_B), isrAB, CHANGE);

  Serial.print("0,0.00\r\n");
}

void loop() {
  static unsigned long last = 0;
  unsigned long now = millis();
  if (now - last >= 50) {
    last = now;

    long c;
    noInterrupts();
    c = g_counts;
    interrupts();

    long pulses = c / 4;                  // x1 等效, 兼容 500线 假设
    float mm = c * MM_PER_COUNT;

    Serial.print(pulses);
    Serial.print(',');
    Serial.print(mm, 2);
    Serial.print("\r\n");
  }
}
