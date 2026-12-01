/*
 * ESP8266 舵机 HTTP 服务端（配合 Mac 端 mac-play-clicker）
 *
 * 烧录前必改：WIFI_SSID / WIFI_PASSWORD / TOKEN
 * 接线：SG90 信号线 -> GPIO5 (NodeMCU 标 D1)；外部 5V 供电；GND 必须与 ESP8266 共地。
 * 注意：不要从 ESP8266 的 3.3V 引脚给舵机供电。
 */
#include <ESP8266WiFi.h>
#include <ESP8266WebServer.h>
#include <ESP8266mDNS.h>
#include <Servo.h>

// ---------------- 用户配置 ----------------
#define WIFI_SSID        "YOUR_WIFI_SSID"
#define WIFI_PASSWORD    "YOUR_WIFI_PASSWORD"
#define TOKEN            "change-me"          // 与 Mac 端 config.json 的 servo.token 一致
#define SERVO_PIN        5                    // D1；避开 GPIO0 / GPIO2 / GPIO15
#define DEFAULT_MIN_US   500
#define DEFAULT_MAX_US   2500
#define DEFAULT_IDLE     90
#define DEFAULT_PRESS    110
#define DEFAULT_HOLD_MS  120

// ---------------- 内部状态 ----------------
ESP8266WebServer server(80);
Servo servo;
bool servoAttached = false;
int curMinUs = DEFAULT_MIN_US;
int curMaxUs = DEFAULT_MAX_US;
int currentAngle = -1;              // -1 表示已松开（无 PWM 输出）
unsigned long lastReconnect = 0;

// ---------------- 工具函数 ----------------
static String jsonEscape(const String &s) {
  String out;
  for (unsigned int i = 0; i < s.length(); i++) {
    char c = s.charAt(i);
    if (c == '"' || c == '\\') { out += '\\'; out += c; }
    else if (c == '\n') out += "\\n";
    else out += c;
  }
  return out;
}

void sendJson(bool ok, const String &msg, const String &extra = "") {
  String body = "{\"ok\":";
  body += ok ? "true" : "false";
  body += ",\"msg\":\"";
  body += jsonEscape(msg);
  body += "\"";
  body += extra;
  body += "}";
  server.send(200, "application/json", body);
}

bool checkToken() {
  if (server.arg("token") != TOKEN) {
    sendJson(false, "令牌不匹配，请检查 Mac 端 servo.token");
    return false;
  }
  return true;
}

long argInt(const char *name, long fallback) {
  if (!server.hasArg(name)) return fallback;
  return server.arg(name).toInt();
}

void applyServo(int angle, int pminUs, int pmaxUs) {
  angle = constrain(angle, 0, 180);
  pminUs = constrain(pminUs, 400, 2800);
  pmaxUs = constrain(pmaxUs, pminUs + 100, 2800);
  if (!servoAttached || pminUs != curMinUs || pmaxUs != curMaxUs) {
    if (servoAttached) servo.detach();
    servo.attach(SERVO_PIN, pminUs, pmaxUs);
    servoAttached = true;
    curMinUs = pminUs;
    curMaxUs = pmaxUs;
  }
  servo.write(angle);
  currentAngle = angle;
}

void detachServo() {
  if (servoAttached) servo.detach();
  servoAttached = false;
  currentAngle = -1;
}

String angleJson() {
  String s = ",\"angle\":";
  s += currentAngle;
  return s;
}

// ---------------- HTTP 接口 ----------------
void handleRoot() {
  String html = "<!doctype html><meta charset='utf-8'><title>ESP8266 舵机</title>";
  html += "<h2>ESP8266 舵机服务</h2>";
  html += "<p>IP: " + WiFi.localIP().toString() + "</p>";
  html += "<p>当前角度: " + String(currentAngle) + "°</p>";
  html += "<p><a href='/api/status?token=" + String(TOKEN) + "'>状态 JSON</a></p>";
  html += "<p>Mac 端面板控制；本页仅用于排查。</p>";
  server.send(200, "text/html; charset=utf-8", html);
}

void handleStatus() {
  if (!checkToken()) return;
  String extra = angleJson();
  extra += ",\"ip\":\""; extra += WiFi.localIP().toString(); extra += "\"";
  extra += ",\"rssi\":"; extra += WiFi.RSSI();
  extra += ",\"uptime_ms\":"; extra += millis();
  extra += ",\"attached\":"; extra += servoAttached ? "true" : "false";
  sendJson(true, "ok", extra);
}

void handleSet() {
  if (!checkToken()) return;
  int angle = (int)argInt("angle", DEFAULT_IDLE);
  int pmin = (int)argInt("pmin", curMinUs);
  int pmax = (int)argInt("pmax", curMaxUs);
  applyServo(angle, pmin, pmax);
  sendJson(true, "角度已设置", angleJson());
}

void handleClick() {
  if (!checkToken()) return;
  int idle = (int)argInt("idle", DEFAULT_IDLE);
  int press = (int)argInt("press", DEFAULT_PRESS);
  int hold = (int)argInt("hold", DEFAULT_HOLD_MS);
  int pmin = (int)argInt("pmin", curMinUs);
  int pmax = (int)argInt("pmax", curMaxUs);
  bool detachAfter = argInt("detach", 1) != 0;

  hold = constrain(hold, 20, 2000);
  applyServo(idle, pmin, pmax);
  delay(250);                       // 给机械动作一点时间
  applyServo(press, pmin, pmax);
  delay(hold);
  applyServo(idle, pmin, pmax);
  delay(250);
  if (detachAfter) detachServo();   // 松开，避免持续抖动力矩
  sendJson(true, "点击完成", angleJson());
}

void handleHome() {
  if (!checkToken()) return;
  int idle = (int)argInt("angle", DEFAULT_IDLE);
  int pmin = (int)argInt("pmin", curMinUs);
  int pmax = (int)argInt("pmax", curMaxUs);
  bool detachAfter = argInt("detach", 1) != 0;
  applyServo(idle, pmin, pmax);
  delay(250);
  if (detachAfter) detachServo();
  sendJson(true, "已回位", angleJson());
}

void handleDetach() {
  if (!checkToken()) return;
  detachServo();
  sendJson(true, "已松开", angleJson());
}

// ---------------- 生命周期 ----------------
void setup() {
  Serial.begin(115200);
  delay(100);
  pinMode(LED_BUILTIN, OUTPUT);
  digitalWrite(LED_BUILTIN, HIGH);   // 板载 LED 低电平点亮，熄灭表示正常

  WiFi.mode(WIFI_STA);
  WiFi.begin(WIFI_SSID, WIFI_PASSWORD);
  Serial.print("连接 WiFi ");
  unsigned long start = millis();
  while (WiFi.status() != WL_CONNECTED && millis() - start < 15000) {
    delay(300);
    Serial.print(".");
  }
  Serial.println();
  if (WiFi.status() == WL_CONNECTED) {
    Serial.print("IP: ");
    Serial.println(WiFi.localIP());
    MDNS.begin("esp-clicker");
    MDNS.addService("http", "tcp", 80);
  } else {
    Serial.println("WiFi 未连接，将在 loop 中重试");
  }

  server.on("/", handleRoot);
  server.on("/api/status", handleStatus);
  server.on("/api/servo/set", handleSet);
  server.on("/api/servo/click", handleClick);
  server.on("/api/servo/home", handleHome);
  server.on("/api/servo/detach", handleDetach);
  server.begin();
  Serial.println("HTTP 服务已启动");

  // 默认上电不输出 PWM，避免舵机接线瞬间自转；如不需要可改成 attach
  // applyServo(DEFAULT_IDLE, DEFAULT_MIN_US, DEFAULT_MAX_US);
}

void loop() {
  server.handleClient();
  MDNS.update();

  if (WiFi.status() != WL_CONNECTED && millis() - lastReconnect > 30000) {
    lastReconnect = millis();
    WiFi.reconnect();
    if (WiFi.status() == WL_CONNECTED) MDNS.begin("esp-clicker");
  }
}
