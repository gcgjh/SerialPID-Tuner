#ifndef BOARD_PICO_H
#define BOARD_PICO_H

#include <stdint.h>

#include "pid_app.h"

/* 板级常量（Pico 原版，RP2040）
 * PWM: GP25 / PWM2A，1 kHz，10 bit（wrap=999）
 * ADC: GP26 / ADC0，12 bit，3.3 V 参考
 * NVM: 2 MB Flash 最后一个 4 KB 扇区（不放进固件映射区）
 */
#define BOARD_PWM_GPIO 25u
#define BOARD_PWM_WRAP 999u
#define BOARD_PWM_LEVEL_MAX (BOARD_PWM_WRAP + 1u)
#define BOARD_PWM_FREQ_HZ 1000u
#define BOARD_PWM_CLKDIV 125.0f

#define BOARD_ADC_GPIO 26u
#define BOARD_ADC_INPUT 0u
#define BOARD_ADC_MAX 4095.0f
#define BOARD_ADC_VREF 3.3f
#define BOARD_ADC_NOMINAL_FS 100.0f

/* 1 = 使用一阶惯性仿真对象（无外接被控对象时首联）
 * 0 = GP26 ADC 单端采样，按 0..3.3 V 线性映射到 0..100
 */
#ifndef BOARD_SIM_PLANT
#define BOARD_SIM_PLANT 1
#endif

/* 一阶惯性对象：K=0.45, T=8 s（与 ESP32 移植默认口径一致） */
#define BOARD_SIM_GAIN 0.45f
#define BOARD_SIM_TAU_S 8.0f
#define BOARD_SIM_DT_MAX_S 0.05f

/* 回调表 */
const pid_app_io_t *board_pico_io(void);
int board_pico_init(void);
void board_pico_task(void);
void board_pico_drain_rx(pid_app_t *app);

uint32_t board_pico_now_ms(void);
void board_pico_note_ctrl_interval(uint32_t gap_ms);
uint32_t board_pico_ctrl_jitter_ms(void);

#endif /* BOARD_PICO_H */
