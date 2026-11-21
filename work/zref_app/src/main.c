/* reference app for function matching: pulls in the kernel objects, USB device_next HID, SPI, GPIO, ADC the vendor images use */
#include <sample_usbd.h>
#include <zephyr/kernel.h>
#include <zephyr/device.h>
#include <zephyr/drivers/gpio.h>
#include <zephyr/drivers/spi.h>
#include <zephyr/usb/usbd.h>
#include <zephyr/usb/class/usbd_hid.h>

static const struct device *hid_dev = DEVICE_DT_GET_ONE(zephyr_hid_device);
K_SEM_DEFINE(rd_sem, 0, 1);
K_MSGQ_DEFINE(btn_q, 8, 8, 4);
K_FIFO_DEFINE(msg_q);
static struct k_work w;
static struct k_timer t;
static uint8_t rep[8];

static void iface_ready(const struct device *dev, const bool ready) { (void)dev; (void)ready; }
static int get_report(const struct device *dev, const uint8_t type, const uint8_t id, const uint16_t len, uint8_t *const buf) { return 0; }
static void sof_cb(const struct device *dev) { k_sem_give(&rd_sem); }
static void in_ready(const struct device *dev, const uint8_t *const r) { k_work_submit(&w); }
static const struct hid_device_ops ops = { .iface_ready = iface_ready, .get_report = get_report, .sof = sof_cb, .input_report_done = in_ready };
static const uint8_t desc[] = HID_MOUSE_REPORT_DESC(2);
static void work_fn(struct k_work *x) { uint8_t b = 0; k_msgq_get(&btn_q, &b, K_NO_WAIT); }
static void tmr_fn(struct k_timer *x) { uint8_t b = 1; k_msgq_put(&btn_q, &b, K_NO_WAIT); }

int main(void)
{
	hid_device_register(hid_dev, desc, sizeof(desc), &ops);
	struct usbd_context *u = sample_usbd_init_device(NULL);
	usbd_enable(u);
	k_work_init(&w, work_fn);
	k_timer_init(&t, tmr_fn, NULL);
	k_timer_start(&t, K_USEC(125), K_USEC(125));
	void *p = k_malloc(24);
	k_fifo_put(&msg_q, p);
	while (1) {
		k_sem_take(&rd_sem, K_FOREVER);
		void *m = k_fifo_get(&msg_q, K_NO_WAIT);
		if (m) k_free(m);
		hid_device_submit_report(hid_dev, sizeof(rep), rep);
	}
	return 0;
}
