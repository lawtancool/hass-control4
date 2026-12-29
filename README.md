# hass-control4

This custom integration for Home Assistant allows control of Control4 devices.

It builds on the official Control4 integration by including **instant device state updates** and **additional supported device types**.

This integration supports:
- light
- alarm control panel
- door/window/motion sensors (as binary sensors)
- thermostats
- fans
- relay devices (as switches)
- lock (only locks that are relay-based in Control4)
- blinds/shades (as covers, stateless open/close/stop)
- Advanced Lighting scenes

## Advanced Lighting scenes

Use `scene.turn_on` to activate a scene programmed in Composer. The Director applies the programmed lighting levels and ramp times. Home Assistant shows when it last activated the scene. This timestamp does not indicate whether the lights still match the scene.

Generated toggle companions are filtered by pyControl4. Reload the integration after adding or renaming scenes in Composer.

## Installation

First, add this repository as a [custom repository](https://www.hacs.xyz/docs/faq/custom_repositories/) in HACS. 

Then, you can use the link below to install the integration through HACS:

[![Open your Home Assistant instance and open a repository inside the Home Assistant Community Store.](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=lawtancool&repository=hass-control4)

Once installed, follow the same setup instructions as the default integration: https://www.home-assistant.io/integrations/control4

### Additional configuration required for alarm control panel

If you are using an alarm control panel, you must go to Home Assistant -> Configuration -> Devices and Services -> Integrations and click "Configure" on the Control4 entry.

In the dialog that appears, choose the Control4 alarm arming modes that you want to correspond to each Home Assistant arming mode. For example, a DSC alarm system uses "Stay" as the "Alarm arm home mode name", and "Away" as the "Alarm arm away mode name". If your alarm system does not use one of the mode names, select `(not set)`. Once you click submit on the dialog, Home Assistant will be able to arm your alarm control panel and detect its state.

## Sending Control4 commands

The `control4.send_command` action sends any command to a Control4 device. This is useful for devices and features that this integration does not support yet.

| Field | Required | Description |
|---|---|---|
| `command` | Yes | Name of the command, exactly as Control4 spells it. |
| `params` | No | Parameters of the command, as `NAME: value` pairs. |
| `entity_id` | One of these | One or more Control4 entities. |
| `item_id` | One of these | One or more Control4 item IDs, for devices without an entity. |

If you set both `entity_id` and `item_id`, only `entity_id` is used.

For example, to ramp a light to 50% over 2 seconds (`TIME` is in milliseconds):

```yaml
action: control4.send_command
data:
  entity_id: light.kitchen
  command: RAMP_TO_LEVEL
  params:
    LEVEL: 50
    TIME: 2000
```

Some commands have no parameters. To send one to several items at once:

```yaml
action: control4.send_command
data:
  item_id:
    - 255
    - 256
  command: ROOM_OFF
```

### Finding a command and its parameters

You can look these up in Composer (Home Edition works):

1. In the programming view, create programming that does what you want.
2. Copy that programming and paste it into a text editor. It is pasted as XML.
3. Use the values from the XML in the action, as shown below.

| In the XML | In the action |
|---|---|
| `<DeviceID>` | `item_id` |
| `<command>` | `command` |
| `<name>` of each `<param>` | Name in `params` |
| `<static>` of each `<param>` | Value in `params` |

For example, this sets the color of a keypad button's LED:

```xml
<DeviceID>832</DeviceID>
...
<devicecommand owneridtype="device" owneriditem="0">
    <command>KEYPAD_BUTTON_COLOR</command>
    <params>
        <param>
            <name>CURRENT_COLOR</name>
            <value type="STRING"><static>ff0000</static></value>
        </param>
        <param>
            <name>BUTTON_ID</name>
            <value type="INTEGER"><static>0</static></value>
        </param>
    </params>
</devicecommand>
```

It becomes:

```yaml
action: control4.send_command
data:
  item_id: 832
  command: KEYPAD_BUTTON_COLOR
  params:
    CURRENT_COLOR: "ff0000"
    BUTTON_ID: 0
```

Put quotes around colors, since YAML reads a value like `000000` as a number.

If a device has an entity, you can also find its item ID in the `item id` attribute of the entity, under Developer tools -> States.

## Disclaimer

This integration is essentially a newer version of the Control4 integration that is included in Home Assistant by default, and will receive new updates faster than the default integration.

This means, however, that this custom integration may not be as stable as the default integration, as the code has not gone through Home Assistant's review process and contains the newest, bleeding-edge features.

This integration is not affiliated with or endorsed by Control4.
