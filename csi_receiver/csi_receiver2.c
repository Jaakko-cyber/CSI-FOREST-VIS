#include <stdio.h>
#include <string.h>
#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_log.h"
#include "nvs_flash.h"
#include "lwip/err.h"
#include "lwip/sys.h"

/* ---- CONFIGURE THESE ---- */
#define WIFI_SSID      "CSI_TX"
#define WIFI_PASS      "csi12345"
#define WIFI_CHANNEL   6
/* ------------------------- */

static const char *TAG = "CSI_RX";
static uint32_t seq = 0;

static void wifi_csi_rx_cb(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf) return;

    printf("CSI_DATA,%lu,%02x:%02x:%02x:%02x:%02x:%02x,%d,%d,%d,[",
        seq++,
        info->mac[0], info->mac[1], info->mac[2],
        info->mac[3], info->mac[4], info->mac[5],
        info->rx_ctrl.rssi,
        info->rx_ctrl.noise_floor,
        info->len);

    for (int i = 0; i < info->len; i++) {
        printf("%d", info->buf[i]);
        if (i < info->len - 1) printf(",");
    }
    printf("]\n");
    fflush(stdout);
}

static void wifi_promiscuous_cb(void *buf, wifi_promiscuous_pkt_type_t type)
{
    /* intentionally empty */
}

static void wifi_init(void)
{
    ESP_LOGI(TAG, "Step 1: Starting wifi_init...");
    
    ESP_LOGI(TAG, "Step 2: Initializing netif...");
    ESP_ERROR_CHECK(esp_netif_init());
    
    ESP_LOGI(TAG, "Step 3: Creating event loop...");
    ESP_ERROR_CHECK(esp_event_loop_create_default());
    
    ESP_LOGI(TAG, "Step 4: Creating default STA...");
    esp_netif_create_default_wifi_sta();

    ESP_LOGI(TAG, "Step 5: Initializing WiFi...");
    wifi_init_config_t cfg = WIFI_INIT_CONFIG_DEFAULT();
    ESP_ERROR_CHECK(esp_wifi_init(&cfg));

    ESP_LOGI(TAG, "Step 6: Setting mode and config...");
    wifi_config_t wifi_config = {
        .sta = {
            .ssid = WIFI_SSID,
            .password = WIFI_PASS,
        },
    };
    ESP_ERROR_CHECK(esp_wifi_set_mode(WIFI_MODE_STA));
    ESP_ERROR_CHECK(esp_wifi_set_config(WIFI_IF_STA, &wifi_config));

    ESP_LOGI(TAG, "Step 7: Starting WiFi...");
    ESP_ERROR_CHECK(esp_wifi_start());

    ESP_LOGI(TAG, "Step 8: Setting channel...");
    ESP_ERROR_CHECK(esp_wifi_set_channel(WIFI_CHANNEL, WIFI_SECOND_CHAN_NONE));

    ESP_LOGI(TAG, "Step 9: Enabling promiscuous mode...");
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous(true));
    ESP_ERROR_CHECK(esp_wifi_set_promiscuous_rx_cb(wifi_promiscuous_cb));

    ESP_LOGI(TAG, "Step 10: Configuring CSI...");
    wifi_csi_config_t csi_config = {
        .lltf_en = true,
        .htltf_en = false,
        .stbc_htltf2_en = false,
        .ltf_merge_en = true,
        .channel_filter_en = false,
        .manu_scale = false,
        .shift = false,
    };
    
    esp_err_t err = esp_wifi_set_csi_config(&csi_config);
    ESP_LOGI(TAG, "Step 11: CSI config returned: %d", err);
    
    if (err != ESP_OK) {
        ESP_LOGE(TAG, "CSI config failed!");
        return;
    }

    ESP_LOGI(TAG, "Step 12: Setting CSI callback...");
    ESP_ERROR_CHECK(esp_wifi_set_csi_rx_cb(wifi_csi_rx_cb, NULL));
    
    ESP_LOGI(TAG, "Step 13: Enabling CSI...");
    ESP_ERROR_CHECK(esp_wifi_set_csi(true));

    ESP_LOGI(TAG, "Step 14: CSI receiver ready on channel %d", WIFI_CHANNEL);
}

void app_main(void)
{
    ESP_LOGI(TAG, "=== APP MAIN STARTED ===");
    
    ESP_LOGI(TAG, "Initializing NVS...");
    esp_err_t ret = nvs_flash_init();
    if (ret == ESP_ERR_NVS_NO_FREE_PAGES || ret == ESP_ERR_NVS_NEW_VERSION_FOUND) {
        ESP_LOGI(TAG, "Erasing NVS...");
        ESP_ERROR_CHECK(nvs_flash_erase());
        ret = nvs_flash_init();
    }
    ESP_ERROR_CHECK(ret);
    ESP_LOGI(TAG, "NVS initialized");

    wifi_init();

    ESP_LOGI(TAG, "=== CSI RECEIVER RUNNING ===");
}