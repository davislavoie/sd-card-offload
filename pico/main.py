# Status light for the SD offload, MicroPython on a Raspberry Pi Pico. NOT TESTED ON HARDWARE YET.
# Wiring: WS2812 data -> GP0, 5V -> VBUS, GND -> GND. Copy to the board: mpremote cp main.py :main.py
import sys, time, select, machine, neopixel

PIN, COUNT = 0, 1
COLORS = {"IDLE": (0, 0, 0), "COPYING": (60, 35, 0), "DONE": (0, 60, 0), "ERROR": (70, 0, 0)}
DONE_FOR_MS = 30 * 60 * 1000             # green goes out after half an hour; red stays

led = neopixel.NeoPixel(machine.Pin(PIN), COUNT)
poll = select.poll()
poll.register(sys.stdin, select.POLLIN)
state, since, line = "IDLE", time.ticks_ms(), ""

while True:
    while poll.poll(0):
        c = sys.stdin.read(1)
        if c in "\r\n":
            if line.strip() in COLORS:
                state, since = line.strip(), time.ticks_ms()
            line = ""
        else:
            line = (line + c)[-16:]
    age = time.ticks_diff(time.ticks_ms(), since)
    if state == "DONE" and age > DONE_FOR_MS:
        state = "IDLE"
    level = 1.0
    if state == "COPYING":               # breathe while copying
        level = 0.25 + 0.75 * abs((age // 10) % 200 - 100) / 100
    led.fill(tuple(int(v * level) for v in COLORS[state]))
    led.write()
    time.sleep_ms(20)
