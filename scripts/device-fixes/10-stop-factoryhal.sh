#!/system/bin/sh
# interfaces.factoryInterface@1.0-service SIGSEGV-crashloops on this ROM (null deref in vendor HAL).
# It is an OPPO factory test service; safe to keep stopped. post-fs-data runs before services start,
# so this prevents the crash loop entirely.
stop interfaces.factoryInterface@1.0-service
