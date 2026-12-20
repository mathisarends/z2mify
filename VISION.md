# 🐝 The vision for z2mify

You should be able to replace a sensor with one from another brand and keep
the Python code that reads it. You should also be able to change how your
home responds to that sensor without changing z2mify.

z2mify is a typed, async Python client for Zigbee2MQTT.

## The four questions z2mify answers

- Which devices and groups are on my network?
- What did they last report?
- What's happening now?
- What can I control?

## What we want to get right

**New hardware should work on day one.** Zigbee2MQTT tells us what each
device can do. If a new sensor exposes temperature and humidity, the same
Python code should read both. If it also measures something we've never
seen before, you should be able to read that property without waiting for
a z2mify release.

**Keep the meaning of each report intact.** A motion sensor sends `true`
three times. That's three reports, even if the value only changed once.
If the broker replays the last report after a restart, your code should
be able to tell it apart from fresh activity.

**Make it easy to test without hardware.** You should be able to replay a night
of sensor traffic, simulate a lost connection and check which commands
your code sent without touching a single light in the house.

## Where z2mify stops

How long should you treat the hallway as occupied after the last motion report?
Should the light come on at full brightness at 3 a.m.? Two homes can give
different answers with identical hardware. Those decisions belong in the
application, along with schedules, history and user interfaces.

Zigbee2MQTT handles pairing, firmware updates and device names. We intend
to stay focused on Zigbee2MQTT and leave support for other home automation
systems to separate clients.

## How we decide what belongs

Does the feature help answer one of the four questions without assuming
how someone runs their home? Reading a thermostat's target temperature
and setting a new one both fit. Choosing the right temperature for an
empty house is up to you.
