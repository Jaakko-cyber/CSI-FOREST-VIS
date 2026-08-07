/*
 * CSI Transmitter — ESP32
 * =======================
 * Starts WPA2 AP "CSI_TX". Once the receiver associates, broadcasts
 * UDP pings at PACKET_RATE_HZ to trigger CSI measurements on the RX.
 *
 * Build:
 *   idf.py set-target esp32
 *   idf.py build flash
 *   (disconnect, power from battery or USB brick — no serial needed)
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
#include "esp_netif.h"
#include "lwip/sockets.h"
#include "lwip/inet.h"

/* ── USER CONFIG ─────────────────────────────────────────── */
#define AP_SSID         "CSI_TX"
#define AP_PASS         "csi12345"      /* ≥ 8 chars */
#define WIFI_CHANNEL    6               /* must match receiver */
#define PACKET_RATE_HZ  100             /* packets/sec → CSI sample rate */
#define BROADCAST_PORT  5555
/* ─────────────────────────────────────────────────────────── */

static const char *TAG = "CSI_TX";
static volatile int sta_count = 0;

static void wifi_event_handler(void *arg, esp_event_base_t base,
                               int32_t id, void *data)
{
    if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STACONNECTED) {
        sta_count++;
        ESP_LOGI(TAG, "STA connected (total=%d)", sta_count);
    } else if (base == WIFI_EVENT && id == WIFI_EVENT_AP_STADISCONNECTED) {
        if (sta_count > 0) sta_count--;
        ESP_LOGI(TAG, "STA disconnected (total=%d)", sta_count);
    }
}

static void wifi_init_ap(void)
{
    ESP_ERROR_CHECK(esp_netif_init());
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    esp_netif_create_default_wifi_ap();

    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_ERROR_CHECK(esp_event_handler_instance_register(
        WIFI_EVENT, ESP_EVENT_ANY_ID, &wifi_event_handler, NULL, NULL));

    wifi_config_t wc = {
        .ap = {
            .channel        = WIFI_CHANNEL,
            .max_connection = 4,
            .authmode       = WIFI_AUTH_WPA2_PSK,
            .pmf_cfg        = { .required = false },
        },
    };
    memcpy(wc.ap.ssid,     AP_SSID, strlen(AP_SSID));
    memcpy(wc.ap.password, AP_PASS, strlen(AP_PASS));
    wc.ap.ssid_len = strlen(AP_SSID);

    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_AP));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_AP, &wc));
    ESP_ERROR_CHECK(esp_wifi_start());
    ESP_ERROR_CHECK(esp_wifi_set_ps(WIFI_PS_NONE));
    /* Lock channel so subcarrier mapping stays stable across packets */
    ESP_ERROR_CHECK(esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE));

    ESP_LOGI(TAG, "AP ready: SSID=%s  ch=%d  %d Hz",
             AP_SSID, WIFI_CHANNEL, PACKET_RATE_HZ);
}

static void tx_task(void *pv)
{
    int sock = socket(AF_INET, SOCK_DGRAM, IPPROTO_IP);

    if (sock < 0) {
        ESP_LOGE(TAG, "socket failed");
        vTaskDelete(NULL);
        return;
    }

    int bc = 1;
    setsockopt(sock,
               SOL_SOCKET,
               SO_BROADCAST,
               &bc,
               sizeof(bc));


    /*
     * Receiver IP:
     * ESP32 AP = 192.168.4.1
     * ESP32 STA = 192.168.4.2
     *
     * Use unicast for CSI triggering.
     */
    struct sockaddr_in dst = {
        .sin_family = AF_INET,
        .sin_port = htons(BROADCAST_PORT),
        .sin_addr.s_addr = inet_addr("192.168.4.2"),
    };


    /*
     * Larger packet forces actual WiFi data frames.
     * Small packets may be optimized/aggregated.
     */
    char ping[200];
    memset(ping, 'A', sizeof(ping));


    uint32_t counter = 0;


    while (1)
    {
        if (sta_count > 0)
        {
            /*
             * Put a changing value in packet
             * so every frame is unique.
             */
            memcpy(ping, &counter, sizeof(counter));

            int ret = sendto(sock,
                 ping,
                 sizeof(ping),
                 0,
                 (struct sockaddr *)&dst,
                 sizeof(dst));

            ESP_LOGI(TAG,
                "ret=%d errno=%d sta=%d",
                ret,
                errno,
                sta_count);

            if (counter % 100 == 0) {
                ESP_LOGI(TAG,
                         "UDP packet %lu sent (%d bytes)",
                         (unsigned long)counter,
                         ret);
            }

            counter++;
        }
        else
        {
            ESP_LOGI(TAG, "Waiting for receiver...");
        }


        vTaskDelay(pdMS_TO_TICKS(1000 / PACKET_RATE_HZ));
    }
}
void app_main(void)
{
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);

    vTaskDelay(pdMS_TO_TICKS(100));
    wifi_init_ap();
    xTaskCreatePinnedToCore(tx_task, "tx_task", 4096, NULL, 5, NULL, 1);
}
