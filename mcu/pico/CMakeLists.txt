cmake_minimum_required(VERSION 3.13)

set(PICO_BOARD pico CACHE STRING "Pico board type")
set(PICO_PLATFORM rp2040 CACHE STRING "Pico platform")

include(pico_sdk_import.cmake)

project(serialpid_pico C CXX ASM)

set(CMAKE_C_STANDARD 11)
set(CMAKE_C_STANDARD_REQUIRED ON)
set(CMAKE_C_EXTENSIONS OFF)
set(CMAKE_CXX_STANDARD 17)
set(CMAKE_CXX_STANDARD_REQUIRED ON)

pico_sdk_init()

set(CORE_DIR "${CMAKE_CURRENT_LIST_DIR}/../Src")
set(CORE_INC "${CMAKE_CURRENT_LIST_DIR}/../Inc")

add_executable(serialpid_pico
    main.c
    board_pico.c
    usb_descriptors.c
    "${CORE_DIR}/pid_comm.c"
    "${CORE_DIR}/pid_calc.c"
    "${CORE_DIR}/pid_app.c"
)

target_include_directories(serialpid_pico PRIVATE
    "${CMAKE_CURRENT_LIST_DIR}"
    "${CORE_INC}"
)

target_compile_options(serialpid_pico PRIVATE
    -Wall
    -Wextra
    -Werror
)

target_link_libraries(serialpid_pico PRIVATE
    pico_stdlib
    hardware_pwm
    hardware_adc
    hardware_flash
    hardware_watchdog
    hardware_sync
    hardware_gpio
    pico_unique_id
    pico_bootrom
    tinyusb_device
)

pico_set_program_name(serialpid_pico "serialpid_pico")
pico_set_program_version(serialpid_pico "0.2.0")
pico_enable_stdio_uart(serialpid_pico 0)
pico_enable_stdio_usb(serialpid_pico 0)
pico_add_extra_outputs(serialpid_pico)
