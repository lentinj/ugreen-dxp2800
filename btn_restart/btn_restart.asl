DefinitionBlock ("", "SSDT", 2, "LOCAL", "GPIOBTN", 0x00000001)
{
    Scope (\_SB)
    {
        Device (RBTN)
        {
            Name (_HID, "PRP0001")
            Name (_UID, One)

            Name (_CRS, ResourceTemplate ()
            {
                // Input-only; avoid requesting config the pad lock would block
                GpioIo (Exclusive, PullDefault, 0, 0, IoRestrictionInputOnly,
                        "\\_SB.GPI0", 0, ResourceConsumer, , )
                {
                    209  // gpiochip line offset of the pad
                }
            })

            Name (_DSD, Package ()
            {
                ToUUID ("daffd814-6eba-4d8c-8a91-bc9bbf4aa301"),
                Package ()
                {
                    Package () { "compatible", "gpio-keys-polled" },
                    Package () { "poll-interval", 20 },
                },
                ToUUID ("dbb8e3e6-5886-4ba6-8795-1319f52a966b"),
                Package ()
                {
                    Package () { "button-0", "BTN0" },
                }
            })

            // Child node describing the key
            Name (BTN0, Package ()
            {
                ToUUID ("daffd814-6eba-4d8c-8a91-bc9bbf4aa301"),
                Package ()
                {
                    Package () { "label", "Reset button" },
                    Package () { "linux,code", 408 },
                    Package () { "debounce-interval", 20 },
                    // Device ref, _CRS index, pin index in resource, active-low
                    Package () { "gpios", Package () { \_SB.RBTN, 0, 0, 1 } },
                }
            })
        }
    }
}
