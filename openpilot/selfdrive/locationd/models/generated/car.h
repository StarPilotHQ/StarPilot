#pragma once
#include "rednose/helpers/ekf.h"
extern "C" {
void car_update_25(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_24(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_30(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_26(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_27(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_29(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_28(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_update_31(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea);
void car_err_fun(double *nom_x, double *delta_x, double *out_8649753610940716592);
void car_inv_err_fun(double *nom_x, double *true_x, double *out_1593322695370645585);
void car_H_mod_fun(double *state, double *out_4598508721294627193);
void car_f_fun(double *state, double dt, double *out_28274111208159881);
void car_F_fun(double *state, double dt, double *out_5513942380493065541);
void car_h_25(double *state, double *unused, double *out_3287245383722200680);
void car_H_25(double *state, double *unused, double *out_5547629643323109402);
void car_h_24(double *state, double *unused, double *out_6099662554392461824);
void car_H_24(double *state, double *unused, double *out_3671049244317246989);
void car_h_30(double *state, double *unused, double *out_7396233433166678495);
void car_H_30(double *state, double *unused, double *out_1019933313195501204);
void car_h_26(double *state, double *unused, double *out_2329815914448335772);
void car_H_26(double *state, double *unused, double *out_1806126324449053178);
void car_h_27(double *state, double *unused, double *out_5891650704530898331);
void car_H_27(double *state, double *unused, double *out_3243527384379444421);
void car_h_29(double *state, double *unused, double *out_6048837372882027476);
void car_H_29(double *state, double *unused, double *out_1530164657509893388);
void car_h_28(double *state, double *unused, double *out_8928436755975231016);
void car_H_28(double *state, double *unused, double *out_3552234359559637186);
void car_h_31(double *state, double *unused, double *out_7278226039233301751);
void car_H_31(double *state, double *unused, double *out_1179918222215701702);
void car_predict(double *in_x, double *in_P, double *in_Q, double dt);
void car_set_mass(double x);
void car_set_rotational_inertia(double x);
void car_set_center_to_front(double x);
void car_set_center_to_rear(double x);
void car_set_stiffness_front(double x);
void car_set_stiffness_rear(double x);
}