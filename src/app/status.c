#include "status.h"

EventGroupHandle_t ks_status;

void status_init(void)
{
    ks_status = xEventGroupCreate();
    configASSERT(ks_status != NULL);
}
