#include "pico/stdlib.h"

#include "board_pico.h"
#include "pid_app.h"
#include "pid_calc.h"

static pid_app_t s_app;

int main(void) {
    pid_cfg_t cfg;

    board_pico_init();

    pid_cfg_default(&cfg);

    /* 默认参数与 STM32 示例 / ESP32 移植保持一致，便于同一套上位机互相对照 */
    cfg.kp = 1.5f;
    cfg.ki = 3.0f;
    cfg.kd = 0.05f;
    cfg.dt = (float)PID_CTRL_PERIOD_MS / 1000.0f;
    cfg.out_min = 0.0f;
    cfg.out_max = 100.0f;
    cfg.mode = PID_DEFAULT_MODE;
    cfg.d_on_pv = true;
    cfg.d_lpf_tau = 0.02f;
    cfg.i_clamp = true;
    pid_app_init(&s_app, board_pico_io(), &cfg);

    uint32_t next_ctrl_ms = board_pico_now_ms();
    uint32_t last_ctrl_ms = next_ctrl_ms;

    while (true) {
        board_pico_task();
        board_pico_drain_rx(&s_app);
        pid_app_poll(&s_app);

        uint32_t now_ms = board_pico_now_ms();
        if ((int32_t)(now_ms - next_ctrl_ms) >= 0) {
            board_pico_note_ctrl_interval(now_ms - last_ctrl_ms);
            last_ctrl_ms = now_ms;

            pid_app_tick(&s_app, now_ms);

            next_ctrl_ms += PID_CTRL_PERIOD_MS;
            if ((int32_t)(now_ms - next_ctrl_ms) >= 0) {
                /* 单圈严重超时后不补跑，直接对齐到下一拍。 */
                next_ctrl_ms = now_ms + PID_CTRL_PERIOD_MS;
            }
        }

        tight_loop_contents();
    }
}
