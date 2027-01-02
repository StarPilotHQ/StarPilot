#include <assert.h>
#include <stdint.h>
#include <stdio.h>
#include <stdbool.h>
#include <string.h>
static uint32_t now_us;
uint32_t board_microsecond_timer_get(void) { return now_us; }
#include "opendbc/safety/can.h"
void board_can_send(CANPacket_t *, uint8_t, bool);
#include "board/paired_safety.h"
static unsigned emitted;
static CANPacket_t frames[2];
void can_set_checksum(CANPacket_t *packet) { packet->checksum = 0U; }
void board_can_send(CANPacket_t *msg, uint8_t bus, bool checked) {
  assert(checked && bus == msg->bus && emitted < 2);
  frames[emitted++] = *msg;
}
static void receive(unsigned addr, unsigned len, uint8_t *data) {
  CANPacket_t packet = {.addr=addr, .data_len_code=len};
  memcpy(packet.data,data,len);
  (void)paired_rx(&packet);
  assert(!redundancy_fault);
}
static void bolt(void) {
  set_experience(32);
  dual_secondary.experience(32);
  assert(paired_setup(4,0xC110)==0);
  now_us = 1000000;
  receive(0x1F5,8,(uint8_t[8]){0,0,0,4});
  receive(0xC9,8,(uint8_t[8]){0});
  receive(0xBD,7,(uint8_t[7]){0});
  receive(0x1C4,8,(uint8_t[8]){0});
  receive(0x184,8,(uint8_t[8]){0});
  receive(0x34A,5,(uint8_t[5]){9,11,9,11,9});
  receive(0x1E1,7,(uint8_t[7]){0,0,0,1,0,16,255});
  receive(0x3D1,8,(uint8_t[8]){0,0,0,0,128});
  now_us += 1000;
  receive(0xC9,8,(uint8_t[8]){0,0,0,32});
  paired_heartbeat(true);
  paired_request(3);
  now_us += 1000;
  CANPacket_t steer={.addr=0x180,.data_len_code=4,.data={8,1}};
  assert(paired_tx(&steer));
  now_us += 1000;
  receive(0xBD,7,(uint8_t[7]){32});
  now_us += 1000;
  receive(0x1F5,8,(uint8_t[8]){0,0,0,7,0,2});
  receive(0xBD,7,(uint8_t[7]){32});
  now_us += 50000;
  paired_request(3);
  assert(!safety.controls_allowed && paired_permissions()==1);
  assert(paired_tx(&steer));
  dual_secondary.setup(19,0,now_us);
  assert(!paired_tx(&steer));
  assert(redundancy_fault && !safety.controls_allowed && !paired_permissions() && !paired_requests());
  assert(paired_setup(4,0xC110)==-1);
  assert(paired_setup(0,0)==0);
  assert(!paired_tx(&steer));
}
int main(int argc,char **argv) {
  assert(argc==2);
  CANPacket_t msg={.addr=0x115,.data_len_code=6};
  if (!strcmp(argv[1],"setup")) {
    assert(paired_setup(SAFETY_GM, 0)==0);
    paired_tick();
    assert(!redundancy_fault);
    safety_setup.gm_pcm_cruise = !safety_setup.gm_pcm_cruise;
    paired_tick();
    assert(redundancy_fault && !safety.controls_allowed && !paired_tx(&msg));
  } else if (!strcmp(argv[1],"ford")) {
    assert(paired_setup(SAFETY_FORD, 32U << 9)==0);
    assert(ford_bp_lateral);
    paired_tick();
    assert(!redundancy_fault);
    desired_path_angle_last ^= 1;
    paired_tick();
    assert(redundancy_fault && !safety.controls_allowed && !paired_tx(&msg));
  } else if (!strcmp(argv[1],"speed") || !strcmp(argv[1],"speed2") || !strcmp(argv[1],"curvature") || !strcmp(argv[1],"pinion")) {
    assert(paired_setup(SAFETY_FORD, 35U << 9)==0);
    assert(ford_bp_pinion_params == &ford_pinion_geometry[1]);
    paired_tick();
    assert(!redundancy_fault);
    if (!strcmp(argv[1],"speed")) {
      vehicle_speed.min ^= 1;
    } else if (!strcmp(argv[1],"speed2")) {
      vehicle_speed_2.values[2] ^= 1;
    } else if (!strcmp(argv[1],"curvature")) {
      curvature_state.desired_last ^= 1;
    } else {
      ford_bp_pinion_params = &ford_pinion_geometry[2];
    }
    paired_tick();
    assert(redundancy_fault && !safety.controls_allowed && !paired_tx(&msg));
  } else if (!strcmp(argv[1],"bolt")) {
    bolt();
  } else if (!strcmp(argv[1],"state")) {
    assert(paired_setup(17,1)==0);
    assert(safety.controls_allowed);
    safety.desired_torque_last ^= 1;
    paired_tick();
    assert(redundancy_fault && !safety.controls_allowed && !paired_tx(&msg));
  } else if (!strcmp(argv[1],"radar")) {
    assert(paired_setup(39,2)==0);
    assert(paired_rx(&msg));
    assert(emitted==2 && frames[0].addr==0x129 && frames[1].addr==0x1A9);
    emitted=0;
    dual_secondary.setup(19,0,now_us);
    now_us += 1000000;
    assert(!paired_rx(&msg) && redundancy_fault && !emitted);
  } else {
    assert(paired_setup(17,1)==0);
    CANPacket_t out={0};
    bool replaced=false;
    assert(paired_forward(&msg,&out,&replaced)==2);
    assert(paired_tx(&msg) && safety.controls_allowed);
    paired_tick();
    check_engaged();
    dual_secondary.check_heartbeat();
    assert(!redundancy_fault);
    safety.controls_allowed=false;
    assert(!paired_tx(&msg) && redundancy_fault && !safety.controls_allowed);
    assert(paired_forward(&msg,&out,&replaced)==-1);
  }
  puts(argv[1]);
}
