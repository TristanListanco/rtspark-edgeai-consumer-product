/* UI task: owns the LCD, LED matrix, buzzer and the product decision logic. */
#ifndef UI_H
#define UI_H

#include <stdint.h>

#include "drivers/lcd.h"
#include "product.h"

void ui_start(void);
const lcd_info_t *ui_lcd_info(void);
/* Ask the UI task to run the self-test and show it on the LCD (any key returns). */
void ui_show_diag(void);

/* Service console requests, carried out by the UI task (it owns the product state). */
typedef enum { UICMD_ARM, UICMD_DISARM, UICMD_LIMITS, UICMD_OFFSET, UICMD_STATUS } ui_cmd_kind_t;
typedef struct {
    uint8_t kind;      /* ui_cmd_kind_t */
    int32_t a, b, c;   /* LIMITS: rh centi, t centi, sustain s; OFFSET: t centi */
} ui_cmd_t;
bool ui_command(const ui_cmd_t *c);
/* Copy of the product state as of the UI task's last step. */
void ui_product_snapshot(product_t *out);

#endif /* UI_H */
