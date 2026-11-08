/**
 * @file    app_host_test.c
 * @brief   应用层主机侧冒烟测试：注入 mock IO，走通 PING/PID_SET/阶跃/遥测。
 *
 * 编译（与 host_test 同目录）：
 *   gcc -std=c11 -Wall -Wextra -I../Inc -I. app_host_test.c \
 *       ../Src/pid_comm.c ../Src/pid_calc.c ../Src/pid_app.c -o app_host_test.exe
 */

#include <stdio.h>
#include <string.h>
#include <stdbool.h>
#include <stdint.h>
#include <stddef.h>

#include "pid_app.h"

static int g_failures = 0;

#define CHECK(cond, msg) do { \
    if (cond) { printf("  PASS %s\n", msg); } \
    else { printf("  FAIL %s (line %d)\n", msg, __LINE__); g_failures++; } \
} while (0)

/* ---------------- mock 平台 ---------------- */

typedef struct {
    uint8_t  tx[4096];
    uint16_t tx_len;
    float    pv;
    float    out;
} mock_t;

static mock_t g_mock;

static bool mock_send(void *ctx, const uint8_t *data, uint16_t len)
{
    mock_t *m = (mock_t *)ctx;
    if ((uint16_t)(m->tx_len + len) > sizeof(m->tx)) {
        return false;
    }
    memcpy(&m->tx[m->tx_len], data, len);
    m->tx_len += len;
    return true;
}

static float mock_read_pv(void *ctx)
{
    return ((mock_t *)ctx)->pv;
}

static void mock_write_out(void *ctx, float out)
{
    ((mock_t *)ctx)->out = out;
}

/* ---------------- 帧收集 ---------------- */

static uint8_t  g_type[32];
static uint16_t g_len[32];
static uint8_t  g_pl[32][250];
static uint16_t g_n;

static void collect(const pid_frame_t *f, void *user)
{
    (void)user;
    if (g_n >= 32u) {
        return;
    }
    g_type[g_n] = f->type;
    g_len[g_n] = f->len;
    if (f->len > 0u) {
        memcpy(g_pl[g_n], f->payload, f->len);
    }
    g_n++;
}

static void drain_tx(pid_app_t *app)
{
    pid_parser_t ps;
    pid_parser_init(&ps);
    g_n = 0u;
    (void)pid_parser_feed(&ps, g_mock.tx, g_mock.tx_len, collect, NULL);
    g_mock.tx_len = 0u;
    (void)app;
}

static void feed(pid_app_t *app, const uint8_t *data, uint16_t len)
{
    pid_app_on_rx_block(app, data, len);
    pid_app_poll(app);
}

static bool f32_close(float a, float b)
{
    float d = a - b;
    if (d < 0.0f) { d = -d; }
    return d < 1e-5f;
}

static void send_pid_set(pid_app_t *app, float kp, float ki, float kd, float sp)
{
    uint8_t pl[16];
    uint8_t buf[PID_MAX_FRAME];
    uint16_t n;

    pid_write_f32le(&pl[0], kp);
    pid_write_f32le(&pl[4], ki);
    pid_write_f32le(&pl[8], kd);
    pid_write_f32le(&pl[12], sp);
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_PID_SET, pl, 16u);
    feed(app, buf, n);
    drain_tx(app);
}

static void send_sp_set(pid_app_t *app, float sp)
{
    uint8_t pl[4];
    uint8_t buf[PID_MAX_FRAME];
    uint16_t n;

    pid_write_f32le(pl, sp);
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_SP_SET, pl, 4u);
    feed(app, buf, n);
    drain_tx(app);
}

static bool ack_echo_is(float kp, float ki, float kd, float sp)
{
    return g_n == 1u && g_type[0] == PID_PKT_PID_ACK &&
           f32_close(pid_read_f32le(&g_pl[0][0]), kp) &&
           f32_close(pid_read_f32le(&g_pl[0][4]), ki) &&
           f32_close(pid_read_f32le(&g_pl[0][8]), kd) &&
           f32_close(pid_read_f32le(&g_pl[0][12]), sp);
}

/** 构造一份 CRC 正确、但 Kp=1e9 的 Flash 快照，用来验证上电复核会丢弃坏值。 */
static bool mock_bad_nvm_load(void *ctx, pid_nvm_t *out)
{
    (void)ctx;
    memset(out, 0, sizeof(*out));
    out->magic = PID_NVM_MAGIC;
    out->kp = 1e9f;
    out->ki = 0.0f;
    out->kd = 0.0f;
    out->sp = 25.0f;
    out->mode = (uint32_t)PID_MODE_POSITIONAL;
    out->crc = pid_crc16_modbus((const uint8_t *)out,
                                (uint16_t)offsetof(pid_nvm_t, crc));
    return true;
}

int main(void)
{
    pid_app_io_t io = {
        .write_output = mock_write_out,
        .read_pv = mock_read_pv,
        .send_frame = mock_send,
        .nvm_load = NULL,
        .nvm_save = NULL,
        .system_reset = NULL,
        .ctx = &g_mock,
    };

    pid_app_t app;
    pid_app_init(&app, &io, NULL);

    uint8_t  buf[PID_MAX_FRAME];
    uint16_t n;

    /* 1) PING -> PONG */
    printf("[App: PING/PONG]\n");
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_PING, NULL, 0u);
    feed(&app, buf, n);
    drain_tx(&app);
    CHECK(g_n == 1u, "PING 回一帧 PONG");
    CHECK(g_n == 1u && g_type[0] == PID_PKT_PONG, "PONG 类型 0x02");
    CHECK(g_n == 1u && g_len[0] == 2u, "PONG 载荷 2 字节");
    CHECK(g_n == 1u && g_pl[0][1] == PID_STATUS_IDLE, "PONG.status=IDLE（首拍前未开始控制）");

    /* 2) PID_SET -> PID_ACK(result=0, 回显参数) */
    printf("[App: PID_SET/ACK]\n");
    uint8_t pl[16];
    pid_write_f32le(&pl[0], 2.0f);
    pid_write_f32le(&pl[4], 0.5f);
    pid_write_f32le(&pl[8], 0.1f);
    pid_write_f32le(&pl[12], 30.0f);
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_PID_SET, pl, 16u);
    feed(&app, buf, n);
    drain_tx(&app);
    CHECK(g_n == 1u && g_type[0] == PID_PKT_PID_ACK, "ACK 类型 0x11");
    CHECK(g_n == 1u && g_len[0] == 17u, "ACK 载荷 17 字节");
    CHECK(g_n == 1u && g_pl[0][16] == PID_ACK_OK, "ACK.result=0 接受");
    if (g_n == 1u) {
        CHECK(f32_close(pid_read_f32le(&g_pl[0][0]), 2.0f), "ACK 回显 Kp");
        CHECK(f32_close(pid_read_f32le(&g_pl[0][4]), 0.5f), "ACK 回显 Ki");
        CHECK(f32_close(pid_read_f32le(&g_pl[0][8]), 0.1f), "ACK 回显 Kd");
        CHECK(f32_close(pid_read_f32le(&g_pl[0][12]), 30.0f), "ACK 回显 SP");
    }

    /* 2b) 有效 PID_SET 应把 IDLE 拉回 RUNNING（B-01 恢复路径） */
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_PING, NULL, 0u);
    feed(&app, buf, n);
    drain_tx(&app);
    CHECK(g_n == 1u && g_pl[0][1] == PID_STATUS_RUNNING, "PID_SET 后 PONG.status=RUNNING");

    /* 3) STEP_START -> STEP_EVENT(RUNNING) */
    printf("[App: STEP_START]\n");
    uint8_t spl[8];
    pid_write_f32le(&spl[0], 5.0f);
    pid_write_u32le(&spl[4], 1000u);
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_STEP_START, spl, 8u);
    feed(&app, buf, n);
    drain_tx(&app);
    CHECK(g_n == 1u && g_type[0] == PID_PKT_STEP_EVENT, "EVENT 类型 0x32");
    CHECK(g_n == 1u && g_pl[0][0] == PID_PHASE_RUNNING, "EVENT.phase=RUNNING");

    /* 3b) 阶跃进行中 PONG.status 必须是 STEPPING */
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_PING, NULL, 0u);
    feed(&app, buf, n);
    drain_tx(&app);
    CHECK(g_n == 1u && g_pl[0][1] == PID_STATUS_STEPPING, "阶跃中 PONG.status=STEPPING");

    /* 4) 跑 1.5s 节拍：阶跃保持结束应回 DONE，并持续上报遥测 */
    printf("[App: tick / telemetry / step done]\n");
    bool saw_done = false;
    uint16_t tel_count = 0u;
    for (uint32_t t = 50u; t <= 1500u; t += 50u) {
        pid_app_tick(&app, t);
        /* 简易一阶植物 */
        g_mock.pv += (app.sp - g_mock.pv) * 0.02f + g_mock.out * 0.002f;
        drain_tx(&app);
        for (uint16_t i = 0u; i < g_n; i++) {
            if (g_type[i] == PID_PKT_STEP_EVENT && g_pl[i][0] == PID_PHASE_DONE) {
                saw_done = true;
            }
            if (g_type[i] == PID_PKT_TELEMETRY) {
                tel_count++;
            }
        }
    }
    CHECK(saw_done, "保持结束后回 STEP_EVENT(DONE)");
    CHECK(tel_count > 0u, "节拍期间上报了遥测帧");
    CHECK(app.step_active == false, "阶跃结束后退出开环");

    /* 5) 非法参数：NaN Kp 应回 BAD_PARAM，不改原参数 */
    printf("[App: bad param]\n");
    send_pid_set(&app, 0.0f / 0.0f, 0.5f, 0.1f, 30.0f); /* NaN */
    CHECK(g_n == 1u && g_pl[0][16] == PID_ACK_BAD_PARAM, "NaN 参数回 BAD_PARAM");

    /* 6) PID_SET 量程：四个参数分别越界，每次都应整帧拒绝且四参不生效 */
    printf("[App: PID_SET range]\n");

    send_pid_set(&app, 10001.0f, 0.5f, 0.1f, 30.0f);          /* Kp 超上限 */
    CHECK(g_n == 1u && g_pl[0][16] == PID_ACK_BAD_PARAM, "Kp 越界回 BAD_PARAM");
    CHECK(ack_echo_is(2.0f, 0.5f, 0.1f, 30.0f), "Kp 越界四参全不生效");

    send_pid_set(&app, 2.0f, -10001.0f, 0.1f, 30.0f);         /* Ki 超负下限 */
    CHECK(g_n == 1u && g_pl[0][16] == PID_ACK_BAD_PARAM, "Ki 越界回 BAD_PARAM");
    CHECK(ack_echo_is(2.0f, 0.5f, 0.1f, 30.0f), "Ki 越界四参全不生效");

    send_pid_set(&app, 2.0f, 0.5f, 1e9f, 30.0f);              /* Kd 荒谬值 */
    CHECK(g_n == 1u && g_pl[0][16] == PID_ACK_BAD_PARAM, "Kd 1e9 回 BAD_PARAM");
    CHECK(ack_echo_is(2.0f, 0.5f, 0.1f, 30.0f), "Kd 越界四参全不生效");

    send_pid_set(&app, 2.0f, 0.5f, 0.1f, 100001.0f);          /* SP 超上限 */
    CHECK(g_n == 1u && g_pl[0][16] == PID_ACK_BAD_PARAM, "SP 越界回 BAD_PARAM");
    CHECK(ack_echo_is(2.0f, 0.5f, 0.1f, 30.0f), "SP 越界四参全不生效");

    /* 边界值应接受；负增益必须放行（反作用执行器） */
    send_pid_set(&app, 10000.0f, -10000.0f, 10000.0f, -100000.0f);
    CHECK(g_n == 1u && g_pl[0][16] == PID_ACK_OK, "量程边界值接受");
    CHECK(ack_echo_is(10000.0f, -10000.0f, 10000.0f, -100000.0f),
          "边界值回显一致（负增益放行）");

    /* 多个参数同时越界：整帧拒绝，一个都不生效 */
    send_pid_set(&app, 10001.0f, -10001.0f, 1e9f, 100001.0f);
    CHECK(g_n == 1u && g_pl[0][16] == PID_ACK_BAD_PARAM, "多参越界回 BAD_PARAM");
    CHECK(ack_echo_is(10000.0f, -10000.0f, 10000.0f, -100000.0f),
          "多参越界四参全不生效");

    /* 7) SP_SET 走同一量程：越界回 ERROR 0x01，旧 SP 继续运行 */
    printf("[App: SP_SET range]\n");
    send_sp_set(&app, 100001.0f);
    CHECK(g_n == 1u && g_type[0] == PID_PKT_ERROR, "SP_SET 越界回 ERROR");
    CHECK(g_n == 1u && g_pl[0][0] == PID_ERR_PARAM, "SP_SET 错误码 PID_ERR_PARAM");
    CHECK(f32_close(app.sp, -100000.0f), "SP_SET 越界旧 SP 不变");
    send_sp_set(&app, 100000.0f); /* 边界值接受，且 SP_SET 不应答 */
    CHECK(g_n == 0u && f32_close(app.sp, 100000.0f), "SP_SET 边界值生效");

    /* 7b) 显式 STOP 后必须是 IDLE，且 tick 不会自行恢复；有效命令才恢复 */
    printf("[App: explicit stop -> IDLE]\n");
    pid_app_stop(&app);
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_PING, NULL, 0u);
    feed(&app, buf, n);
    drain_tx(&app);
    CHECK(g_n == 1u && g_pl[0][1] == PID_STATUS_IDLE, "pid_app_stop 后 PONG.status=IDLE");
    pid_app_tick(&app, 2000u);
    drain_tx(&app);
    CHECK(app.control_enabled == false && app.stopped == true, "STOP 后 tick 不自行恢复控制");
    send_sp_set(&app, 20.0f);
    n = pid_frame_encode(buf, sizeof(buf), PID_PKT_PING, NULL, 0u);
    feed(&app, buf, n);
    drain_tx(&app);
    CHECK(g_n == 1u && g_pl[0][1] == PID_STATUS_RUNNING, "有效 SP_SET 后恢复 RUNNING");

    /* 8) NVM 上电复核：历史快照 Kp=1e9 必须丢弃，回落默认值 */
    printf("[App: NVM range]\n");
    pid_app_io_t bad_io = io;
    bad_io.nvm_load = mock_bad_nvm_load;
    pid_app_t recovered;
    pid_app_init(&recovered, &bad_io, NULL);
    CHECK(f32_close(recovered.pid.cfg.kp, 1.0f), "越界 NVM 的 Kp 被丢弃（回默认 1.0）");
    CHECK(f32_close(recovered.sp, 0.0f), "越界 NVM 的 SP 被丢弃（回默认 0.0）");

    if (g_failures == 0) {
        printf("\nALL APP HOST TESTS PASSED\n");
        return 0;
    }
    printf("\n%d FAILURE(S)\n", g_failures);
    return 1;
}
