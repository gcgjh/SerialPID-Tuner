#include "tusb.h"

#include <stdint.h>
#include <string.h>

#include "pico/unique_id.h"

#define USB_VID 0x2E8A
#define USB_PID 0x0005

#define ITF_NUM_CDC 0
#define ITF_NUM_CDC_DATA 1
#define ITF_NUM_TOTAL 2

#define EPNUM_CDC_NOTIF 0x81
#define EPNUM_CDC_OUT 0x02
#define EPNUM_CDC_IN 0x82

#define CONFIG_TOTAL_LEN (TUD_CONFIG_DESC_LEN + TUD_CDC_DESC_LEN)

static const tusb_desc_device_t desc_device = {
    .bLength = sizeof(tusb_desc_device_t),
    .bDescriptorType = TUSB_DESC_DEVICE,
    .bcdUSB = 0x0200,
    .bDeviceClass = TUSB_CLASS_MISC,
    .bDeviceSubClass = MISC_SUBCLASS_COMMON,
    .bDeviceProtocol = MISC_PROTOCOL_IAD,
    .bMaxPacketSize0 = CFG_TUD_ENDPOINT0_SIZE,
    .idVendor = USB_VID,
    .idProduct = USB_PID,
    .bcdDevice = 0x0100,
    .iManufacturer = 0x01,
    .iProduct = 0x02,
    .iSerialNumber = 0x03,
    .bNumConfigurations = 0x01,
};

static const uint8_t desc_configuration[] = {
    TUD_CONFIG_DESCRIPTOR(1, ITF_NUM_TOTAL, 0, CONFIG_TOTAL_LEN, 0x00, 100),
    TUD_CDC_DESCRIPTOR(ITF_NUM_CDC, 4, EPNUM_CDC_NOTIF, 8, EPNUM_CDC_OUT,
                       EPNUM_CDC_IN, CFG_TUD_CDC_EP_BUFSIZE),
};

enum {
    STRID_LANGID = 0,
    STRID_MANUFACTURER,
    STRID_PRODUCT,
    STRID_SERIAL,
    STRID_CDC,
};

static char s_serial[2 * PICO_UNIQUE_BOARD_ID_SIZE_BYTES + 1];
static uint16_t s_desc_str[32 + 1];

static const char s_langid[] = {0x09, 0x04};
static const char *const string_desc_arr[] = {
    s_langid,           /* 0: LangID 0x0409 en-US */
    "SerialPID",        /* 1: Manufacturer */
    "SerialPID Pico",   /* 2: Product */
    NULL,               /* 3: Serial (unique ID) */
    "SerialPID CDC",    /* 4: CDC interface */
};

uint8_t const *tud_descriptor_device_cb(void) {
    return (uint8_t const *)&desc_device;
}

uint8_t const *tud_descriptor_configuration_cb(uint8_t index) {
    (void)index;
    return desc_configuration;
}

uint16_t const *tud_descriptor_string_cb(uint8_t index, uint16_t langid) {
    (void)langid;

    size_t chr_count;

    switch (index) {
    case STRID_LANGID:
        memcpy(&s_desc_str[1], string_desc_arr[0], 2);
        chr_count = 1;
        break;

    case STRID_SERIAL:
        if (s_serial[0] == '\0') {
            pico_get_unique_board_id_string(s_serial, (uint32_t)sizeof(s_serial));
        }
        chr_count = strlen(s_serial);
        break;

    default: {
        if ((size_t)index >= (sizeof(string_desc_arr) / sizeof(string_desc_arr[0]))) {
            return NULL;
        }
        const char *str = string_desc_arr[index];
        if (str == NULL) {
            return NULL;
        }
        chr_count = strlen(str);
        break;
    }
    }

    size_t const max_count = (sizeof(s_desc_str) / sizeof(s_desc_str[0])) - 1u;
    if (chr_count > max_count) {
        chr_count = max_count;
    }

    if (index != STRID_LANGID) {
        const char *str;
        if (index == STRID_SERIAL) {
            str = s_serial;
        } else {
            str = string_desc_arr[index];
        }
        for (size_t i = 0; i < chr_count; i++) {
            s_desc_str[1 + i] = (uint16_t)str[i];
        }
    }

    s_desc_str[0] = (uint16_t)((TUSB_DESC_STRING << 8) | (2u * chr_count + 2u));
    return s_desc_str;
}
