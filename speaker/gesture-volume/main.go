// Continuous volume control for the first-generation Yandex Station Mini.
//
// The VL53L0X only measures distance (in centimetres as reported by the STM
// driver). Once a hand comes close, volume follows the hand height:
// every 3 cm farther from the sensor is +10%, every 3 cm closer is -10%.
// The starting point is remembered for the whole gesture, so moving the hand
// up and back down changes the volume back by the same amount. Absolute
// volume_set calls are used, not the slower up/down buttons.
package main

import (
	"bufio"
	"bytes"
	"context"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"net"
	"net/http"
	"os"
	"os/exec"
	"strconv"
	"strings"
	"syscall"
	"time"
)

const (
	eventDevice = "/dev/input/event0"
	eventSize   = 16
	evAbs       = 3
	absDistance = 25

	sensorEnable     = "/sys/devices/virtual/input/input0/enable_ps_sensor"
	sensorDebug      = "/sys/devices/virtual/input/input0/enable_debug"
	pulsarFlag       = "/data/pulsar/enabled"
	lockPath         = "/tmp/pulsar-gesture-volume.lock"
	volumeBridgeAddr = "127.0.0.1:8766"
	volumeBridgePath = "/data/alpine/opt/mini1-aio/volume_bridge.py"
	tokenPath        = "/data/pulsar/gesture-volume.token"
	haBasePath       = "/data/pulsar/gesture-volume.ha"
	entityPath       = "/data/pulsar/gesture-volume.entity"
	btEntityPath     = "/data/pulsar/gesture-volume.bluetooth-entity"

	defaultHABase          = "http://192.168.3.124:8123"
	defaultPlayerEntity    = "media_player.iandeks_stantsiia_mini_media_player"
	defaultBluetoothEntity = "switch.gostinaia_iandeks_stantsiia_mini_bluetooth_speaker"
	defaultBluetoothSensor = "sensor.gostinaia_iandeks_stantsiia_mini_bluetooth"

	// The sensor reports centimetres on this device. The continuous control
	// starts only when the hand is near, so bringing it from far away does not
	// first turn the volume down several steps.
	startDistance  = 20 // cm
	maxValidDist   = 100
	cmPerStep      = 3.0
	percentPerStep = 10

	tickInterval      = 100 * time.Millisecond
	enabledCheckEvery = 2 * time.Second
)

type volumeState struct {
	active   bool
	anchor   int32
	base     int
	step     int
	lastSent int
}

func clampVolume(v int) int {
	if v < 0 {
		return 0
	}
	if v > 100 {
		return 100
	}
	return v
}

func writeControl(path, value string) error {
	f, err := os.OpenFile(path, os.O_WRONLY, 0)
	if err != nil {
		return err
	}
	defer f.Close()
	_, err = f.WriteString(value)
	return err
}

func readToken() (string, error) {
	b, err := os.ReadFile(tokenPath)
	if err != nil {
		return "", err
	}
	t := strings.TrimSpace(string(b))
	if t == "" {
		return "", errors.New("empty Home Assistant token")
	}
	return t, nil
}

func readHABase() string {
	b, err := os.ReadFile(haBasePath)
	if err == nil {
		if s := strings.TrimRight(strings.TrimSpace(string(b)), "/"); s != "" {
			return s
		}
	}
	return defaultHABase
}

func readPlayerEntity() string {
	b, err := os.ReadFile(entityPath)
	if err == nil {
		if s := strings.TrimSpace(string(b)); s != "" {
			return s
		}
	}
	return defaultPlayerEntity
}

func readBluetoothEntity() string {
	b, err := os.ReadFile(btEntityPath)
	if err == nil {
		if s := strings.TrimSpace(string(b)); s != "" {
			return s
		}
	}
	return defaultBluetoothEntity
}

// startVolumeBridge keeps the optional local Pulsar volume API alive. The
// Python bridge single-instances itself with a lock; if it is already running,
// the extra process exits immediately. If aioesphomeapi/control files are not
// installed, the helper simply falls back to the old HA REST path.
func startVolumeBridge() {
	if _, err := os.Stat(volumeBridgePath); err != nil {
		return
	}
	logFile, err := os.OpenFile("/tmp/volume-bridge.log", os.O_CREATE|os.O_WRONLY|os.O_APPEND, 0o644)
	if err != nil {
		log.Printf("open volume bridge log: %v", err)
		return
	}
	cmd := exec.Command("/usr/sbin/chroot", "/data/alpine",
		"/usr/bin/python3", "/opt/mini1-aio/volume_bridge.py")
	cmd.Stdout = logFile
	cmd.Stderr = logFile
	cmd.SysProcAttr = &syscall.SysProcAttr{Setsid: true}
	err = cmd.Start()
	_ = logFile.Close()
	if err != nil {
		log.Printf("start volume bridge: %v", err)
		return
	}
	_ = cmd.Process.Release()
}

// localVolume asks the always-running Python bridge on loopback. It uses Pulsar's
// own ESPHome API, so it works without Wi-Fi, Home Assistant or a token.
func localVolume(command string) (int, error) {
	conn, err := net.DialTimeout("tcp", volumeBridgeAddr, 300*time.Millisecond)
	if err != nil {
		return 0, err
	}
	defer conn.Close()
	_ = conn.SetDeadline(time.Now().Add(2 * time.Second))
	if _, err := io.WriteString(conn, command+"\n"); err != nil {
		return 0, err
	}
	line, err := bufio.NewReader(conn).ReadString('\n')
	if err != nil {
		return 0, err
	}
	fields := strings.Fields(line)
	if len(fields) != 2 || fields[0] != "OK" {
		return 0, fmt.Errorf("local volume bridge: %s", strings.TrimSpace(line))
	}
	n, err := strconv.Atoi(fields[1])
	if err != nil {
		return 0, err
	}
	return clampVolume(n), nil
}

func getVolume(client *http.Client, token, base, entity string) (int, error) {
	lvl, localErr := localVolume("GET")
	if localErr == nil {
		return lvl, nil
	}
	if token == "" {
		return 0, fmt.Errorf("local volume unavailable: %w", localErr)
	}
	n, haErr := getVolumeHA(client, token, base, entity)
	if haErr != nil {
		return 0, fmt.Errorf("local: %v; HA: %w", localErr, haErr)
	}
	return n, nil
}

func getVolumeHA(client *http.Client, token, base, entity string) (int, error) {
	req, err := http.NewRequest(http.MethodGet, base+"/api/states/"+entity, nil)
	if err != nil {
		return 0, err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	resp, err := client.Do(req)
	if err != nil {
		return 0, err
	}
	defer resp.Body.Close()
	if resp.StatusCode != http.StatusOK {
		return 0, fmt.Errorf("state: HTTP %d", resp.StatusCode)
	}
	var state struct {
		Attributes struct {
			VolumeLevel *float64 `json:"volume_level"`
		} `json:"attributes"`
	}
	if err := json.NewDecoder(resp.Body).Decode(&state); err != nil {
		return 0, err
	}
	if state.Attributes.VolumeLevel == nil {
		return 0, errors.New("media_player has no volume_level")
	}
	return clampVolume(int(math.Round(*state.Attributes.VolumeLevel * 100))), nil
}

func setVolume(client *http.Client, token, base, entity string, percent int) error {
	if _, err := localVolume(fmt.Sprintf("SET %d", percent)); err == nil {
		return nil
	} else if token == "" {
		return fmt.Errorf("local volume unavailable: %w", err)
	} else {
		if haErr := setVolumeHA(client, token, base, entity, percent); haErr != nil {
			return fmt.Errorf("local: %v; HA: %w", err, haErr)
		}
		return nil
	}
}

func setVolumeHA(client *http.Client, token, base, entity string, percent int) error {
	body, _ := json.Marshal(map[string]any{
		"entity_id":    entity,
		"volume_level": float64(percent) / 100.0,
	})
	req, err := http.NewRequest(http.MethodPost,
		base+"/api/services/media_player/volume_set",
		bytes.NewReader(body))
	if err != nil {
		return err
	}
	req.Header.Set("Authorization", "Bearer "+token)
	req.Header.Set("Content-Type", "application/json")
	resp, err := client.Do(req)
	if err != nil {
		return err
	}
	defer resp.Body.Close()
	_, _ = io.Copy(io.Discard, resp.Body)
	if resp.StatusCode < 200 || resp.StatusCode >= 300 {
		return fmt.Errorf("volume_set: HTTP %d", resp.StatusCode)
	}
	return nil
}

// pulsarBluetoothOn reads the persisted Pulsar Bluetooth switch. The helper
// runs on the speaker host, where state.conf is always visible.
func pulsarBluetoothOn() (bool, error) {
	data, err := os.ReadFile("/data/pulsar/state.conf")
	if err != nil {
		return false, err
	}
	for _, line := range strings.Split(string(data), "\n") {
		switch strings.TrimSpace(line) {
		case "bluetooth_enabled=1":
			return true, nil
		case "bluetooth_enabled=0":
			return false, nil
		}
	}
	return false, errors.New("bluetooth_enabled not found in state.conf")
}

// bluetoothState reports local BlueZ state: any connected source and whether
// the adapter is currently advertising a pairing window.
func bluetoothState() (connected, discoverable bool, err error) {
	ctx, cancel := context.WithTimeout(context.Background(), 5*time.Second)
	show, err := exec.CommandContext(ctx, "/usr/sbin/chroot", "/data/alpine",
		"/usr/bin/bluetoothctl", "show").Output()
	cancel()
	if err != nil {
		return false, false, err
	}
	discoverable = strings.Contains(string(show), "Discoverable: yes")
	ctx2, cancel2 := context.WithTimeout(context.Background(), 5*time.Second)
	out, err := exec.CommandContext(ctx2, "/usr/sbin/chroot", "/data/alpine",
		"/usr/bin/bluetoothctl", "devices", "Connected").Output()
	cancel2()
	if err != nil {
		return false, discoverable, err
	}
	for _, line := range strings.Split(string(out), "\n") {
		if strings.HasPrefix(strings.TrimSpace(line), "Device ") {
			connected = true
		}
	}
	return connected, discoverable, nil
}

// openBluetoothPairingLocal calls Pulsar's own switch through its loopback
// ESPHome API. It needs neither Home Assistant nor Wi-Fi and opens the real
// Pulsar pairing window (with the built-in blue chasing LED indicator).
func openBluetoothPairingLocal() error {
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	defer cancel()
	out, err := exec.CommandContext(ctx, "/usr/sbin/chroot", "/data/alpine",
		"/usr/bin/python3", "/opt/mini1-aio/control.py", "on").CombinedOutput()
	if err != nil {
		msg := strings.TrimSpace(string(out))
		if len(msg) > 220 {
			msg = msg[len(msg)-220:]
		}
		return fmt.Errorf("local Pulsar switch: %v: %s", err, msg)
	}
	return nil
}

// tryConnectPaired asks BlueZ to connect to each bonded device. BlueZ and the
// agent stay in the Alpine chroot; the helper runs on the speaker host.
func tryConnectPaired() bool {
	ctx, cancel := context.WithTimeout(context.Background(), 12*time.Second)
	out, err := exec.CommandContext(ctx, "/usr/sbin/chroot", "/data/alpine",
		"/usr/bin/bluetoothctl", "devices", "Paired").Output()
	cancel()
	if err != nil {
		log.Printf("watch: list paired failed: %v", err)
		return false
	}
	for _, line := range strings.Split(string(out), "\n") {
		f := strings.Fields(line)
		if len(f) < 2 || f[0] != "Device" || strings.Count(f[1], ":") != 5 {
			continue
		}
		mac := f[1]
		ctx2, cancel2 := context.WithTimeout(context.Background(), 15*time.Second)
		comb, err := exec.CommandContext(ctx2, "/usr/sbin/chroot", "/data/alpine",
			"/usr/bin/bluetoothctl", "connect", mac).CombinedOutput()
		cancel2()
		if err == nil {
			log.Printf("watch: connected to paired %s", mac)
			return true
		}
		msg := strings.TrimSpace(string(comb))
		if i := strings.LastIndexByte(msg, '\n'); i >= 0 {
			msg = msg[i+1:]
		}
		log.Printf("watch: connect %s failed: %v %s", mac, err, msg)
	}
	return false
}

// maintainBluetooth keeps Bluetooth searching while it is enabled and nobody
// is connected. It retries bonded phones and, when the Pulsar pairing window
// closes, asks Pulsar to open it again. It never re-enables Bluetooth when the
// user switched it off: Pulsar reports "off" in that case.
func maintainBluetooth() {
	var lastWindow, lastConnect time.Time
	for {
		time.Sleep(4 * time.Second)
		enabled, err := pulsarBluetoothOn()
		if err != nil || !enabled {
			continue
		}
		connected, discoverable, err := bluetoothState()
		if err != nil {
			continue
		}
		if connected {
			continue
		}
		if time.Since(lastConnect) >= 15*time.Second {
			lastConnect = time.Now()
			if tryConnectPaired() {
				time.Sleep(2 * time.Second)
				continue
			}
		}
		if !discoverable && time.Since(lastWindow) >= 8*time.Second {
			if err := openBluetoothPairingLocal(); err != nil {
				log.Printf("watch: pairing window request failed: %v", err)
			} else {
				lastWindow = time.Now()
				log.Printf("watch: local pairing window requested")
			}
		}
	}
}

func readEvents(out chan<- int32) {
	f, err := os.Open(eventDevice)
	if err != nil {
		log.Printf("open %s: %v", eventDevice, err)
		return
	}
	buf := make([]byte, eventSize)
	for {
		if _, err := io.ReadFull(f, buf); err != nil {
			log.Printf("read %s: %v", eventDevice, err)
			return
		}
		typ := binary.LittleEndian.Uint16(buf[8:10])
		code := binary.LittleEndian.Uint16(buf[10:12])
		if typ == evAbs && code == absDistance {
			val := int32(binary.LittleEndian.Uint32(buf[12:16]))
			select {
			case out <- val:
			default:
				// Never block the sensor reader; a dropped sample is harmless.
			}
		}
	}
}

func main() {
	log.SetFlags(log.LstdFlags | log.Lmicroseconds)
	log.SetPrefix("gesture-volume: ")

	lockFile, err := os.OpenFile(lockPath, os.O_CREATE|os.O_RDWR, 0600)
	if err != nil {
		log.Fatal(err)
	}
	if err := syscall.Flock(int(lockFile.Fd()), syscall.LOCK_EX|syscall.LOCK_NB); err != nil {
		log.Printf("already running: %v", err)
		return
	}
	defer lockFile.Close()

	startVolumeBridge()
	token, err := readToken()
	if err != nil {
		log.Printf("HA token unavailable (%v); using local Pulsar volume bridge only", err)
		token = ""
	}
	base := readHABase()
	entity := readPlayerEntity()
	if err := writeControl(sensorDebug, "0\n"); err != nil {
		log.Printf("disable sensor debug: %v", err)
	}
	if err := writeControl(sensorEnable, "1\n"); err != nil {
		log.Fatalf("enable gesture sensor: %v", err)
	}
	log.Printf("started; sensor enabled; local bridge=%s; HA=%s; entity=%s; HA fallback=%v; 3 cm = 10%%; start distance=%d cm",
		volumeBridgeAddr, base, entity, token != "", startDistance)

	events := make(chan int32, 32)
	go readEvents(events)

	client := &http.Client{Timeout: 3 * time.Second}
	go maintainBluetooth()
	state := volumeState{lastSent: -1}
	ticker := time.NewTicker(tickInterval)
	defer ticker.Stop()
	lastEnabledCheck := time.Now()

	for {
		select {
		case d := <-events:
			if d <= 0 || d > maxValidDist {
				if state.active {
					log.Printf("hand left; last volume %d%%", state.lastSent)
					state = volumeState{active: false, lastSent: state.lastSent}
				}
				continue
			}
			if !state.active {
				if d > startDistance {
					continue
				}
				lvl, err := getVolume(client, token, base, entity)
				if err != nil {
					log.Printf("read current volume: %v", err)
					continue
				}
				state = volumeState{active: true, anchor: d, base: lvl, lastSent: lvl}
				log.Printf("hand near at %d cm; base volume %d%%", d, lvl)
				continue
			}
			// int(...) truncates towards zero: deltas in (-3,3) keep the same
			// step, +3..+6 gives +1, -3..-6 gives -1, etc.
			step := int(float64(d-state.anchor) / cmPerStep)
			if step == state.step {
				continue
			}
			state.step = step
			target := clampVolume(state.base + step*percentPerStep)
			if target == state.lastSent {
				continue
			}
			if err := setVolume(client, token, base, entity, target); err != nil {
				log.Printf("set volume %d%%: %v", target, err)
				continue
			}
			state.lastSent = target
			log.Printf("distance %d cm (anchor %d, delta %+d): %d%% -> %d%%",
				d, state.anchor, d-state.anchor, state.base+step*percentPerStep, target)
		case now := <-ticker.C:
			if now.Sub(lastEnabledCheck) >= enabledCheckEvery {
				lastEnabledCheck = now
				if _, err := os.Stat(pulsarFlag); err != nil {
					log.Printf("Pulsar disabled; turning gesture sensor off and exiting")
					if state.active {
						_ = writeControl(sensorEnable, "0\n")
					} else {
						_ = writeControl(sensorEnable, "0\n")
					}
					return
				}
			}
		}
	}
}
