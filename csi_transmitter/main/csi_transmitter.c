/*
 * CSI Transmitter Firmware for ESP32 (classic)
 * --------------------------------------------
 * Flash this to the TRANSMITTER ESP32. It only needs power (battery or
 * USB) — no serial connection to your computer required.
 *
 * It starts an AP "CSI_TX". The receiver associates to it. This task
 * then floods small packets to the (single) connected station, and each
 * packet triggers a CSI measurement on the receiver.
 *
 * Build with ESP-IDF:
 *   idf.py set-target esp32
 *   idf.py build flash
 *
 * PACKET_RATE_HZ controls CSI sample rate. 100 Hz is a good POC value.
 */

#include <stdio.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_log.h"
#include "nvs_flash.h"
#include "lwip/sockets.h"
#include "lwip/err.h"
#include "lwip/sys.h"
#include "esp_netif.h"

/* ---- CONFIGURE THESE ---- */
#define AP_SSID        "CSI_TX"
#define AP_PASS        "csi12345"     /* min 8 chars */
#define WIFI_CHANNEL   6              /* must match receiver */
#define PACKET_RATE_HZ 10            /* packets/sec -> CSI sample rate */
#define BROADCAST_PORT 5555
/* ------------------------- */

static const char *TAG = "CSI_TX";
static volatile int sta_connected = 0;

static void tx_task(void *pvParameters)
{
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);
    if (sock < 0) {
        ESP_LOGE(TAG, "Failed to create socket");
        vTaskDelete(NULL);
        return;
    }

    int broadcast = 1;
    setsockopt(sock, SOL_SOCKET, SO_BROADCAST, &broadcast, sizeof(broadcast));

    struct sockaddr_in dest = {
        .sin_family      = AF_INET,
        .sin_port        = htons(BROADCAST_PORT),
        .sin_addr.s_addr = htonl(INADDR_BROADCAST),
    };

    const char *payload = "CSI_PING";
    const TickType_t delay = pdMS_TO_TICKS(1000 / PACKET_RATE_HZ);

    ESP_LOGI(TAG, "TX task ready at %d Hz on channel %d", PACKET_RATE_HZ, WIFI_CHANNEL);

    while (1) {
        /* Only blast packets once a station (the receiver) is connected.
         * Broadcasting to nobody produces no useful CSI and wastes air. */
        if (sta_connected) {
            sendto(sock, payload, strlen(payload), 0,
                   (struct sockaddr *)&dest, sizeof(dest));
        }
        vTaskDelay(delay);
    }
}

static void wifi_event_handler(void *arg, esp_event_base_t event_base,
                               int32_t event_id, void *event_data)
{
    if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_AP_STACONNECTED) {
        sta_connected++;
        ESP_LOGI(TAG, "Station connected (count=%d)", sta_connected);
    } else if (event_base == WIFI_EVENT && event_id == WIFI_EVENT_AP_STADISCONNECTED) {
        if (sta_connected > 0) sta_connected--;
        ESP_LOGI(TAG, "Station disconnected (count=%d)", sta_connected);
    }
}

static void wifi_init_ap(void)
{
    ESP_LOGI(TAG, "Initializing WiFi AP...");

    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_ap();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));

    wifi_config_t wifi_config = {
        .ap = {
            .ssid           = AP_SSID,
            .ssid_len       = strlen(AP_SSID),
            .channel        = WIFI_CHANNEL,
            .password       = AP_PASS,
            .max_connection = 4,
            .authmode       = WIFI_AUTH_WPA2_PSK,
            .pmf_cfg        = { .required = false },
        },
    };

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &wifi_config));
    ESP_ERROR_CHECK(esp_wifi_start());

    /* Lock the AP to a fixed channel so CSI subcarrier mapping is stable. */
    ESP_ERROR_CHECK(esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE));

    ESP_LOGI(TAG, "AP started: SSID=%s channel=%d", AP_SSID, WIFI_CHANNEL);
}

void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES ||
        ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    vTaskDelay(pdMS_TO_TICKS(100));

    wifi_init_ap();

    xTaskCreatePinnedToCore(tx_task, "tx_task", 4096, NULL, 5, NULL, 1);
}
