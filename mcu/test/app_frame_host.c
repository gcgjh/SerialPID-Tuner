/**
 * @file    app_frame_host.c
 * @brief   固件帧级执行器：从 stdin 逐行读十六进制帧，回写固件实际发出的应答帧。
 *
 * 供 PC 侧「固件 vs 模拟器」数据驱动对比测试使用：同一份命令序列分别喂本执行器
 * 与 ``serialpid.sim.engine``，逐字节比较应答帧。只做协议透传，不判断业务对错。
 *
 * 编译（在 mcu/test 目录）：
 *   gcc -std=c11 -Wall -Wextra -I../Inc -I. app_frame_host.c \
 *       ../Src/pid_comm.c ../Src/pid_calc.c ../Src/pid_app.c -o app_frame_host.exe
 *
 * 输入：每行一帧的十六进制字节（帧头/长度/类型/载荷/CRC/帧尾完整帧）。
 * 输出：对应每行输入，输出固件发出的全部应答帧（十六进制拼接；无应答输出 "-"）。
 */

#include <ctype.h>
#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <stdio.h>
#include <string.h>

#include "pid_app.h"

typedef struct {
    uint8_t  tx[4096];
    uint16_t tx_len;
} capture_t;

static capture_t g_cap;

static bool mock_send(void *ctx, const uint8_t *data, uint16_t len)
{
    capture_t *c = (capture_t *)ctx;
    if ((uint16_t)(c->tx_len + len) > sizeof(c->tx)) {
        return false;
    }
    memcpy(&c->tx[c->tx_len], data, len);
    c->tx_len = (uint16_t)(c->tx_len + len);
    return true;
}

static float mock_read_pv(void *ctx)
{
    (void)ctx;
    return 20.0f;
}

static void mock_write_out(void *ctx, float out)
{
    (void)ctx;
    (void)out;
}

static int hexval(int ch)
{
    if ((ch >= '0') && (ch <= '9')) {
        return ch - '0';
    }
    if ((ch >= 'a') && (ch <= 'f')) {
        return ch - 'a' + 10;
    }
    if ((ch >= 'A') && (ch <= 'F')) {
        return ch - 'A' + 10;
    }
    return -1;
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
        .ctx = &g_cap,
    };
    pid_app_t app;

    g_cap.tx_len = 0u;
    pid_app_init(&app, &io, NULL);

    char line[8192];
    while (fgets(line, sizeof(line), stdin) != NULL) {
        size_t n = strlen(line);
        while ((n > 0u) && ((line[n - 1u] == '\n') || (line[n - 1u] == '\r'))) {
            line[--n] = '\0';
        }
        if (n == 0u) {
            continue;
        }

        uint8_t frame[PID_MAX_FRAME];
        uint16_t frame_len = 0u;
        size_t i;
        bool ok = true;
        for (i = 0u; i + 1u < n; i += 2u) {
            int hi = hexval(line[i]);
            int lo = hexval(line[i + 1u]);
            if ((hi < 0) || (lo < 0) || (frame_len >= (uint16_t)sizeof(frame))) {
                ok = false;
                break;
            }
            frame[frame_len++] = (uint8_t)((hi << 4) | lo);
        }
        if ((i != n) || (!ok)) {
            printf("ERR\n");
            fflush(stdout);
            continue;
        }

        g_cap.tx_len = 0u;
        pid_app_on_rx_block(&app, frame, frame_len);
        pid_app_poll(&app);

        if (g_cap.tx_len == 0u) {
            printf("-\n");
        } else {
            for (uint16_t k = 0u; k < g_cap.tx_len; k++) {
                printf("%02X", g_cap.tx[k]);
            }
            printf("\n");
        }
        fflush(stdout);
    }
    return 0;
}
