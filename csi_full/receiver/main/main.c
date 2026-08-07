/*
 * CSI Receiver — ESP32 (IDF v5.x / v6.x)
 * ======================================
 *
 * Connects to transmitter AP "CSI_TX".
 * Captures CSI after association.
 * Streams CSV:
 *
 * CSI_DATA,<seq>,<mac>,<rssi>,<noise>,<len>,[i0,q0,...]
 */

#include <stdio.h>
#include <string.h>

#include "freertos/FreeRTOS.h"
#include "freertos/task.h"
#include "freertos/queue.h"

#include "esp_wifi.h"
#include "esp_event.h"
#include "esp_log.h"
#include "esp_timer.h"
#include "esp_heap_caps.h"

#include "nvs_flash.h"
#include "esp_netif.h"


/* ── USER CONFIG ─────────────────────────────────────────── */

#define WIFI_SSID       "CSI_TX"
#define WIFI_PASS       "csi12345"
#define WIFI_CHANNEL    6


/* ── CSI BUFFER ──────────────────────────────────────────── */

#define CSI_BUF_BYTES   256
#define CSI_QUEUE_LEN   32


static const char *TAG = "CSI_RX";


/* ── CSI MESSAGE ────────────────────────────────────────── */

typedef struct {

    uint32_t seq;
    uint32_t ts_ms;

    uint8_t mac[6];

    int8_t rssi;
    int8_t noise_floor;

    uint16_t len;

    int8_t buf[CSI_BUF_BYTES];

} csi_msg_t;


_Static_assert(sizeof(csi_msg_t) <= 300,
    "CSI message too large");


static QueueHandle_t csi_queue;

static volatile uint32_t seq = 0;
static volatile uint32_t dropped = 0;



/* ── CSI CALLBACK ───────────────────────────────────────── */

static void wifi_csi_cb(void *ctx, wifi_csi_info_t *info)
{
    if (!info || !info->buf)
        return;


    csi_msg_t msg;


    msg.seq = seq++;

    msg.ts_ms =
        (uint32_t)(esp_timer_get_time() / 1000ULL);


    msg.rssi =
        info->rx_ctrl.rssi;


    msg.noise_floor =
        info->rx_ctrl.noise_floor;


    msg.len =
        (info->len > CSI_BUF_BYTES)
        ? CSI_BUF_BYTES
        : (uint16_t)info->len;


    memcpy(msg.mac, info->mac, 6);

    memcpy(msg.buf,
           info->buf,
           msg.len);



    if (xQueueSend(csi_queue, &msg, 0) != pdTRUE)
    {
        dropped++;
    }
}



/* ── CSI PRINT TASK ─────────────────────────────────────── */

static void csi_print_task(void *arg)
{
    csi_msg_t msg;


    while (1)
    {

        if (xQueueReceive(
                csi_queue,
                &msg,
                portMAX_DELAY) != pdTRUE)
            continue;



        if (msg.seq % 200 == 0)
        {
            ESP_LOGI(TAG,
                "seq=%lu queue=%d/%d dropped=%lu heap=%lu RSSI=%d",
                (unsigned long)msg.seq,
                uxQueueMessagesWaiting(csi_queue),
                CSI_QUEUE_LEN,
                (unsigned long)dropped,
                (unsigned long)esp_get_free_heap_size(),
                msg.rssi);
        }



        printf(
            "CSI_DATA,%lu,%02x:%02x:%02x:%02x:%02x:%02x,%d,%d,%d,[",
            (unsigned long)msg.seq,

            msg.mac[0],
            msg.mac[1],
            msg.mac[2],
            msg.mac[3],
            msg.mac[4],
            msg.mac[5],

            msg.rssi,
            msg.noise_floor,
            msg.len
        );


        for (int i = 0; i < msg.len; i++)
        {
            printf("%d", msg.buf[i]);

            if (i < msg.len - 1)
                printf(",");
        }


        printf("]\n");

        fflush(stdout);
    }
}



/* ── WIFI EVENTS ────────────────────────────────────────── */

static void wifi_event_handler(
        void *arg,
        esp_event_base_t base,
        int32_t id,
        void *data)
{

    if (base == WIFI_EVENT &&
        id == WIFI_EVENT_STA_START)
    {
        esp_wifi_connect();
    }



    else if (base == WIFI_EVENT &&
             id == WIFI_EVENT_STA_DISCONNECTED)
    {
        ESP_LOGW(TAG,
                 "Disconnected. Reconnecting...");

        esp_wifi_connect();
    }



    else if (base == WIFI_EVENT &&
             id == WIFI_EVENT_STA_CONNECTED)
    {

        ESP_LOGI(TAG,
                 "Associated — enabling CSI");


        /*
         * IMPORTANT:
         * ESP-IDF 5/6 requires CSI configuration
         * after association.
         */


        wifi_csi_config_t csi_cfg =
        {
            .lltf_en           = true,
            .htltf_en          = true,

            .stbc_htltf2_en    = true,

            .ltf_merge_en      = true,

            .channel_filter_en = false,

            .manu_scale        = false,

            .shift             = false
        };



        esp_err_t err;


        err = esp_wifi_set_csi_config(&csi_cfg);

        ESP_LOGI(TAG,
                 "CSI config: %s",
                 esp_err_to_name(err));



        err = esp_wifi_set_csi_rx_cb(
                wifi_csi_cb,
                NULL);

        ESP_LOGI(TAG,
                 "CSI callback: %s",
                 esp_err_to_name(err));



        err = esp_wifi_set_csi(true);

        ESP_LOGI(TAG,
                 "CSI enable: %s",
                 esp_err_to_name(err));
    }
}



/* ── WIFI INIT ──────────────────────────────────────────── */

static void wifi_init(void)
{

    ESP_ERROR_CHECK(
        esp_netif_init());


    ESP_ERROR_CHECK(
        esp_event_loop_create_default());


    esp_netif_create_default_wifi_sta();



    wifi_init_config_t cfg =
        WIFI_INIT_CONFIG_DEFAULT();


    ESP_ERROR_CHECK(
        esp_wifi_init(&cfg));



    ESP_ERROR_CHECK(
        esp_event_handler_instance_register(
            WIFI_EVENT,
            ESP_EVENT_ANY_ID,
            &wifi_event_handler,
            NULL,
            NULL));



    wifi_config_t wc = {0};


    strncpy(
        (char *)wc.sta.ssid,
        WIFI_SSID,
        sizeof(wc.sta.ssid));


    strncpy(
        (char *)wc.sta.password,
        WIFI_PASS,
        sizeof(wc.sta.password));



    ESP_ERROR_CHECK(
        esp_wifi_set_mode(
            WIFI_MODE_STA));


    ESP_ERROR_CHECK(
        esp_wifi_set_config(
            WIFI_IF_STA,
            &wc));



    ESP_ERROR_CHECK(
        esp_wifi_start());



    ESP_LOGI(TAG,
             "WiFi started. Waiting for %s...",
             WIFI_SSID);
}




/* ── MAIN ──────────────────────────────────────────────── */

void app_main(void)
{

    esp_err_t ret =
        nvs_flash_init();



    if (ret == ESP_ERR_NVS_NO_FREE_PAGES ||
        ret == ESP_ERR_NVS_NEW_VERSION_FOUND)
    {
        ESP_ERROR_CHECK(
            nvs_flash_erase());

        ret =
            nvs_flash_init();
    }



    ESP_ERROR_CHECK(ret);



    ESP_LOGI(TAG,
             "Free heap: %lu",
             (unsigned long)
             esp_get_free_heap_size());



    csi_queue =
        xQueueCreate(
            CSI_QUEUE_LEN,
            sizeof(csi_msg_t));



    configASSERT(csi_queue);



    ESP_LOGI(TAG,
             "Queue: %d x %u bytes",
             CSI_QUEUE_LEN,
             sizeof(csi_msg_t));



    xTaskCreatePinnedToCore(
        csi_print_task,
        "csi_print",
        8192,
        NULL,
        5,
        NULL,
        1);



    wifi_init();



    ESP_LOGI(TAG,
             "=== CSI RECEIVER RUNNING ===");
}