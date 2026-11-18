#include "board_pico.h"

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "hardware/adc.h"
#include "hardware/flash.h"
#include "hardware/gpio.h"
#include "hardware/pwm.h"
#include "hardware/regs/addressmap.h"
#include "hardware/sync.h"
#include "hardware/watchdog.h"
#include "pico/bootrom.h"
#include "pico/stdlib.h"
#include "tusb.h"

#include "pid_comm.h"

#define BOARD_NVM_OFFSET \
    ((uint32_t)PICO_FLASH_SIZE_BYTES - (uint32_t)FLASH_SECTOR_SIZE)
#define BOARD_NVM_PAGES (FLASH_SECTOR_SIZE / FLASH_PAGE_SIZE)

static bool s_bootloader_request;

#if BOARD_SIM_PLANT
static float s_sim_pv;
static float s_sim_out;
static uint32_t s_sim_last_ms;
#endif

static uint32_t s_ctrl_min_ms = UINT32_MAX;
static uint32_t s_ctrl_max_ms;
static uint32_t s_ctrl_samples;

static uint32_t board_now_ms(void) {
    return (uint32_t)(time_us_32() / 1000u);
}

/* ---------------------------- IO 回调 ---------------------------- */

static void bsp_write_output(void *ctx, float out_percent) {
    (void)ctx;

    if (out_percent < 0.0f) {
        out_percent = 0.0f;
    }
    if (out_percent > 100.0f) {
        out_percent = 100.0f;
    }

#if BOARD_SIM_PLANT
    s_sim_out = out_percent;
#endif

    float level = out_percent * (float)BOARD_PWM_LEVEL_MAX / 100.0f;
    pwm_set_gpio_level(BOARD_PWM_GPIO, (uint16_t)(level + 0.5f));
}

static float bsp_read_pv(void *ctx) {
    (void)ctx;

#if BOARD_SIM_PLANT
    uint32_t now = board_now_ms();
    float dt = (float)(now - s_sim_last_ms) / 1000.0f;
    s_sim_last_ms = now;
    if (dt > BOARD_SIM_DT_MAX_S) {
        dt = BOARD_SIM_DT_MAX_S;
    }
    s_sim_pv += ((BOARD_SIM_GAIN * s_sim_out) - s_sim_pv) * dt / BOARD_SIM_TAU_S;
    if (s_sim_pv < 0.0f) {
        s_sim_pv = 0.0f;
    }
    if (s_sim_pv > 100.0f) {
        s_sim_pv = 100.0f;
    }
    return s_sim_pv;
#else
    /* 单端 ADC，12 bit。未做校准：按 3.3 V 线性映射，精度仅供首联观察。 */
    return ((float)adc_read() * BOARD_ADC_NOMINAL_FS / BOARD_ADC_MAX);
#endif
}

static bool bsp_send_frame(void *ctx, const uint8_t *data, uint16_t len) {
    (void)ctx;

    if (!tud_cdc_n_connected(0)) {
        return false;
    }

    uint32_t wrote = tud_cdc_n_write(0, data, (uint32_t)len);
    tud_cdc_n_write_flush(0);
    return wrote == (uint32_t)len;
}

static bool nvm_record_valid(const pid_nvm_t *record) {
    if (record->magic != PID_NVM_MAGIC) {
        return false;
    }
    return record->crc ==
           pid_crc16_modbus((const uint8_t *)record,
                            (uint16_t)offsetof(pid_nvm_t, crc));
}

static bool bsp_nvm_load(void *ctx, pid_nvm_t *out) {
    (void)ctx;

    /* 4 KB 扇区切成 16 个 256 B 记录，从新到旧找第一条 magic+CRC 合法的。
     * 这样每次保存只编程一页，避免每次擦 4 KB 造成控制节拍抖动。 */
    for (uint32_t page = BOARD_NVM_PAGES; page > 0u; page--) {
        const pid_nvm_t *record = (const pid_nvm_t *)(
            XIP_BASE + BOARD_NVM_OFFSET + ((page - 1u) * FLASH_PAGE_SIZE));
        if (nvm_record_valid(record)) {
            memcpy(out, record, sizeof(*out));
            return true;
        }
    }
    return false;
}

static bool bsp_nvm_save(void *ctx, const pid_nvm_t *in) {
    (void)ctx;

    uint32_t target_page = BOARD_NVM_PAGES;
    for (uint32_t page = 0u; page < BOARD_NVM_PAGES; page++) {
        const uint8_t *record = (const uint8_t *)(
            XIP_BASE + BOARD_NVM_OFFSET + (page * FLASH_PAGE_SIZE));
        bool blank = true;
        for (uint32_t i = 0u; i < sizeof(pid_nvm_t); i++) {
            if (record[i] != 0xFFu) {
                blank = false;
                break;
            }
        }
        if (blank) {
            target_page = page;
            break;
        }
    }

    if (target_page == BOARD_NVM_PAGES) {
        target_page = 0u;
        uint32_t ints = save_and_disable_interrupts();
        flash_range_erase(BOARD_NVM_OFFSET, FLASH_SECTOR_SIZE);
        restore_interrupts(ints);
    }

    uint8_t page_data[FLASH_PAGE_SIZE];
    memset(page_data, 0xFF, sizeof(page_data));
    memcpy(page_data, in, sizeof(*in));

    uint32_t ints = save_and_disable_interrupts();
    flash_range_program(BOARD_NVM_OFFSET + (target_page * FLASH_PAGE_SIZE),
                        page_data, FLASH_PAGE_SIZE);
    restore_interrupts(ints);

    const void *verify = (const void *)(
        XIP_BASE + BOARD_NVM_OFFSET + (target_page * FLASH_PAGE_SIZE));
    return memcmp(verify, page_data, sizeof(*in)) == 0;
}

static void bsp_system_reset(void *ctx) {
    (void)ctx;

    /* 软复位整片 RP2040；USB 会重新枚举，上位机串口句柄需重开。
     * delay_ms 必须非 0：watchdog 的 load=0 不会触发，给 10 ms 让它复位。 */
    watchdog_reboot(0, 0, 10);
    while (true) {
        tight_loop_contents();
    }
}

static const pid_app_io_t s_io = {
    .ctx = NULL,
    .write_output = bsp_write_output,
    .read_pv = bsp_read_pv,
    .send_frame = bsp_send_frame,
    .nvm_load = bsp_nvm_load,
    .nvm_save = bsp_nvm_save,
    .system_reset = bsp_system_reset,
};

const pid_app_io_t *board_pico_io(void) {
    return &s_io;
}

/* ---------------------------- USB / 板级初始化 ---------------------------- */

void tud_cdc_line_coding_cb(uint8_t itf, cdc_line_coding_t const *p_line_coding) {
    if ((itf != 0u) || (p_line_coding == NULL)) {
        return;
    }
    /* 1200 baud touch：主机打开再关闭串口即进 BOOTSEL，免按键烧录。 */
    if (p_line_coding->bit_rate == 1200u) {
        s_bootloader_request = true;
    }
}

static void board_init_pwm(void) {
    gpio_set_function(BOARD_PWM_GPIO, GPIO_FUNC_PWM);
    uint slice = pwm_gpio_to_slice_num(BOARD_PWM_GPIO);

    pwm_config cfg = pwm_get_default_config();
    pwm_config_set_wrap(&cfg, BOARD_PWM_WRAP);
    pwm_config_set_clkdiv(&cfg, BOARD_PWM_CLKDIV);
    pwm_init(slice, &cfg, true);
    pwm_set_gpio_level(BOARD_PWM_GPIO, 0);
}

static void board_init_adc(void) {
    adc_init();
    adc_gpio_init(BOARD_ADC_GPIO);
    adc_select_input(BOARD_ADC_INPUT);
}

int board_pico_init(void) {
    if (!tusb_init()) {
        return -1;
    }

    board_init_pwm();
    board_init_adc();

#if BOARD_SIM_PLANT
    s_sim_pv = 0.0f;
    s_sim_out = 0.0f;
    s_sim_last_ms = board_now_ms();
#endif

    return 0;
}

void board_pico_task(void) {
    /* TinyUSB 是协作式轮询：必须每圈调用，否则收发都不会推进。 */
    tud_task();

    if (s_bootloader_request) {
        s_bootloader_request = false;
        reset_usb_boot(0, 0);
    }
}

void board_pico_drain_rx(pid_app_t *app) {
    if (app == NULL) {
        return;
    }

    uint8_t buf[64];
    while (tud_cdc_n_available(0) > 0u) {
        uint32_t n = tud_cdc_n_read(0, buf, (uint32_t)sizeof(buf));
        if (n == 0u) {
            break;
        }
        pid_app_on_rx_block(app, buf, (uint16_t)n);
    }
}

uint32_t board_pico_now_ms(void) {
    return board_now_ms();
}

void board_pico_note_ctrl_interval(uint32_t gap_ms) {
    if ((gap_ms == 0u) || (gap_ms > 1000u)) {
        return;
    }
    if (gap_ms < s_ctrl_min_ms) {
        s_ctrl_min_ms = gap_ms;
    }
    if (gap_ms > s_ctrl_max_ms) {
        s_ctrl_max_ms = gap_ms;
    }
    s_ctrl_samples++;
}

uint32_t board_pico_ctrl_jitter_ms(void) {
    if (s_ctrl_samples < 2u) {
        return 0u;
    }
    return s_ctrl_max_ms - s_ctrl_min_ms;
}
