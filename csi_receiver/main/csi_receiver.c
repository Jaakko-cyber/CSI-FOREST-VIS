/*
 * CSI Receiver Firmware for ESP32 (classic)
 * -----------------------------------------
 * Flash this to the RECEIVER ESP32 — the one plugged into your computer
 * over USB. Python reads CSI lines from its serial output.
 *
 * It connects (STA) to the transmitter's AP "CSI_TX". Once associated,
 * every packet from the TX triggers a CSI measurement, which we stream
 * over serial as CSV.
 *
 * Build with ESP-IDF (v5.x or v6.x):
 *   idf.py set-target esp32
 *   idf.py build flash monitor
 *
 * IMPORTANT serial baud: set monitor/Python to 921600 (see sdkconfig
 * CONFIG_ESP_CONSOLE_UART_BAUDRATE, or just match BAUD_RATE in Python).
 */

#include <stdio.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_heap_caps.h"
#include "nvs_flash.h"

/* ---- CONFIGURE THESE ---- */
#define WIFI_SSID      "CSI_TX"
#define WIFI_PASS      "csi12345"
#define WIFI_CHANNEL   6
/* ------------------------- */

#define CSI_QUEUE_LEN  64
#define CSI_BUF_MAX    256

static const char *TAG = "CSI_RX";
static uint32_t seq = 0;
static uint32_t dropped = 0;
static QueueHandle_t csi_queue;

typedef struct {
    uint32_t seq;
    uint8_t  mac[6];
    int8_t   rssi;
    int8_t   noise_floor;
    int      len;
    int8_t   buf[CSI_BUF_MAX];
} csi_msg_t;

/* NOTE: this callback runs in the WiFi task context, NOT an ISR.
 * Use the regular (non-FromISR) queue API here. The original code's
 * xQueueSendFromISR was the main bug. */
static void wifi_csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf) return;

    csi_msg_t msg;
    msg.seq         = seq++;
    msg.rssi        = info->rx_ctrl.rssi;
    msg.noise_floor = info->rx_ctrl.noise_floor;
    msg.len         = (info->len > CSI_BUF_MAX) ? CSI_BUF_MAX : info->len;
    memcpy(msg.mac, info->mac, 6);
    memcpy(msg.buf, info->buf, msg.len);

    if (xQueueSend(csi_queue, &msg, 0) != pdTRUE) {
        dropped++;
    }
}

static void csi_print_task(void *arg)
{
    csi_msg_t msg;
    while (1) {
        if (xQueueReceive(csi_queue, &msg, portMAX_DELAY)) {

            if (msg.seq % 100 == 0) {
                ESP_LOGI(TAG, "seq=%lu | queue=%d/%d | dropped=%lu | heap=%lu",
                    (unsigned long)msg.seq,
                    uxQueueMessagesWaiting(csi_queue),
                    CSI_QUEUE_LEN,
                    (unsigned long)dropped,
                    (unsigned long)esp_get_free_heap_size());
            }

            printf("CSI_DATA,%lu,%02x:%02x:%02x:%02x:%02x:%02x,%d,%d,%d,[",
                (unsigned long)msg.seq,
                msg.mac[0], msg.mac[1], msg.mac[2],
                msg.mac[3], msg.mac[4], msg.mac[5],
                msg.rssi, msg.noise_floor, msg.len);

            for (int i = 0; i < msg.len; i++) {
                printf("%d", msg.buf[i]);
                if (i < msg.len - 1) printf(",");
            }
            printf("]\n");
            fflush(stdout);
        }
    }
}

/* WiFi event handler: (re)connect on start and on disconnect */
static void wifi_event_handler(void *arg, esp_event_base_t event_base,
                               int32_t event_id, void *event_data)
{
    if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_START) {
        esp_wifi_connect();
    } else if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_DISCONNECTED) {
        ESP_LOGW(TAG, "Disconnected from AP, reconnecting...");
        esp_wifi_connect();
    } else if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_STA_CONNECTED) {
        ESP_LOGI(TAG, "Connected to AP, CSI should start flowing.");
    }
}

static void wifi_init(void)
{
    ESP_LOGI(TAG, "Initializing netif...");
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_sta();

    ESP_LOGI(TAG, "Initializing WiFi...");
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));

    wifi_config_t wifi_config = { 0 };
    strncpy((char *)wifi_config.sta.ssid, WIFI_SSID, sizeof(wifi_config.sta.ssid));
    strncpy((char *)wifi_config.sta.password, WIFI_PASS, sizeof(wifi_config.sta.password));

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_config));
    ESP_ERROR_CHECK(esp_wifi_start());

    ESP_LOGI(TAG, "Configuring CSI...");
    /* Field names below are for ESP-IDF v5.x / v6.x.
     * If you are on IDF v4.x and get "unknown field" errors, the older
     * names were: lltf_en, htltf_en, stbc_htltf2_en, ltf_merge_en,
     * channel_filter_en, manu_scale, shift  (same set, struct unchanged
     * in most v4 releases). The v6 API change you hit earlier was the
     * field set below — these are current. */
    wifi_csi_config_t csi_config = {
        .lltf_en           = true,
        .htltf_en          = true,
        .stbc_htltf2_en    = true,
        .ltf_merge_en      = true,
        .channel_filter_en = false,
        .manu_scale        = false,
        .shift             = false,
    };
    ESP_ERROR_CHECK(esp_wifi_set_csi_config(&csi_config));
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(wifi_csi_rx_cb, NULL));
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));

    ESP_LOGI(TAG, "CSI receiver ready, associating to %s...", WIFI_SSID);
}

void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    csi_queue = xQueueCreate(CSI_QUEUE_LEN, sizeof(csi_msg_t));
    configASSERT(csi_queue);

    xTaskCreatePinnedToCore(csi_print_task, "csi_print", 8192, NULL, 5, NULL, 1);

    wifi_init();

    ESP_LOGI(TAG, "=== CSI RECEIVER RUNNING ===");
}
