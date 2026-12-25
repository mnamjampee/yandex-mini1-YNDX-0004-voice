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
	"bytes"
	"encoding/binary"
	"encoding/json"
	"errors"
	"fmt"
	"io"
	"log"
	"math"
	"net/http"
	"os"
	"strings"
	"syscall"
	"time"
)

const (
	eventDevice = "/dev/input/event0"
	eventSize   = 16
	evAbs       = 3
	absDistance = 25

	sensorEnable = "/sys/devices/virtual/input/input0/enable_ps_sensor"
	sensorDebug  = "/sys/devices/virtual/input/input0/enable_debug"
	pulsarFlag   = "/data/pulsar/enabled"
	lockPath     = "/tmp/pulsar-gesture-volume.lock"
	tokenPath    = "/data/pulsar/gesture-volume.token"
	haBasePath   = "/data/pulsar/gesture-volume.ha"
	entityPath   = "/data/pulsar/gesture-volume.entity"

	defaultHABase       = "http://192.168.3.124:8123"
	defaultPlayerEntity = "media_player.iandeks_stantsiia_mini_media_player"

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

func getVolume(client *http.Client, token, base, entity string) (int, error) {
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

	token, err := readToken()
	if err != nil {
		log.Fatalf("read token: %v", err)
	}
	base := readHABase()
	entity := readPlayerEntity()
	if err := writeControl(sensorDebug, "0\n"); err != nil {
		log.Printf("disable sensor debug: %v", err)
	}
	if err := writeControl(sensorEnable, "1\n"); err != nil {
		log.Fatalf("enable gesture sensor: %v", err)
	}
	log.Printf("started; sensor enabled; HA=%s; entity=%s; 3 cm = 10%%; start distance=%d cm", base, entity, startDistance)

	events := make(chan int32, 32)
	go readEvents(events)

	client := &http.Client{Timeout: 3 * time.Second}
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
