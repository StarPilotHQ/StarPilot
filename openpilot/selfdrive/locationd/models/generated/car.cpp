#include "car.h"

namespace {
#define DIM 9
#define EDIM 9
#define MEDIM 9
typedef void (*Hfun)(double *, double *, double *);

double mass;

void set_mass(double x){ mass = x;}

double rotational_inertia;

void set_rotational_inertia(double x){ rotational_inertia = x;}

double center_to_front;

void set_center_to_front(double x){ center_to_front = x;}

double center_to_rear;

void set_center_to_rear(double x){ center_to_rear = x;}

double stiffness_front;

void set_stiffness_front(double x){ stiffness_front = x;}

double stiffness_rear;

void set_stiffness_rear(double x){ stiffness_rear = x;}
const static double MAHA_THRESH_25 = 3.8414588206941227;
const static double MAHA_THRESH_24 = 5.991464547107981;
const static double MAHA_THRESH_30 = 3.8414588206941227;
const static double MAHA_THRESH_26 = 3.8414588206941227;
const static double MAHA_THRESH_27 = 3.8414588206941227;
const static double MAHA_THRESH_29 = 3.8414588206941227;
const static double MAHA_THRESH_28 = 3.8414588206941227;
const static double MAHA_THRESH_31 = 3.8414588206941227;

/******************************************************************************
 *                      Code generated with SymPy 1.14.0                      *
 *                                                                            *
 *              See http://www.sympy.org/ for more information.               *
 *                                                                            *
 *                         This file is part of 'ekf'                         *
 ******************************************************************************/
void err_fun(double *nom_x, double *delta_x, double *out_8649753610940716592) {
   out_8649753610940716592[0] = delta_x[0] + nom_x[0];
   out_8649753610940716592[1] = delta_x[1] + nom_x[1];
   out_8649753610940716592[2] = delta_x[2] + nom_x[2];
   out_8649753610940716592[3] = delta_x[3] + nom_x[3];
   out_8649753610940716592[4] = delta_x[4] + nom_x[4];
   out_8649753610940716592[5] = delta_x[5] + nom_x[5];
   out_8649753610940716592[6] = delta_x[6] + nom_x[6];
   out_8649753610940716592[7] = delta_x[7] + nom_x[7];
   out_8649753610940716592[8] = delta_x[8] + nom_x[8];
}
void inv_err_fun(double *nom_x, double *true_x, double *out_1593322695370645585) {
   out_1593322695370645585[0] = -nom_x[0] + true_x[0];
   out_1593322695370645585[1] = -nom_x[1] + true_x[1];
   out_1593322695370645585[2] = -nom_x[2] + true_x[2];
   out_1593322695370645585[3] = -nom_x[3] + true_x[3];
   out_1593322695370645585[4] = -nom_x[4] + true_x[4];
   out_1593322695370645585[5] = -nom_x[5] + true_x[5];
   out_1593322695370645585[6] = -nom_x[6] + true_x[6];
   out_1593322695370645585[7] = -nom_x[7] + true_x[7];
   out_1593322695370645585[8] = -nom_x[8] + true_x[8];
}
void H_mod_fun(double *state, double *out_4598508721294627193) {
   out_4598508721294627193[0] = 1.0;
   out_4598508721294627193[1] = 0.0;
   out_4598508721294627193[2] = 0.0;
   out_4598508721294627193[3] = 0.0;
   out_4598508721294627193[4] = 0.0;
   out_4598508721294627193[5] = 0.0;
   out_4598508721294627193[6] = 0.0;
   out_4598508721294627193[7] = 0.0;
   out_4598508721294627193[8] = 0.0;
   out_4598508721294627193[9] = 0.0;
   out_4598508721294627193[10] = 1.0;
   out_4598508721294627193[11] = 0.0;
   out_4598508721294627193[12] = 0.0;
   out_4598508721294627193[13] = 0.0;
   out_4598508721294627193[14] = 0.0;
   out_4598508721294627193[15] = 0.0;
   out_4598508721294627193[16] = 0.0;
   out_4598508721294627193[17] = 0.0;
   out_4598508721294627193[18] = 0.0;
   out_4598508721294627193[19] = 0.0;
   out_4598508721294627193[20] = 1.0;
   out_4598508721294627193[21] = 0.0;
   out_4598508721294627193[22] = 0.0;
   out_4598508721294627193[23] = 0.0;
   out_4598508721294627193[24] = 0.0;
   out_4598508721294627193[25] = 0.0;
   out_4598508721294627193[26] = 0.0;
   out_4598508721294627193[27] = 0.0;
   out_4598508721294627193[28] = 0.0;
   out_4598508721294627193[29] = 0.0;
   out_4598508721294627193[30] = 1.0;
   out_4598508721294627193[31] = 0.0;
   out_4598508721294627193[32] = 0.0;
   out_4598508721294627193[33] = 0.0;
   out_4598508721294627193[34] = 0.0;
   out_4598508721294627193[35] = 0.0;
   out_4598508721294627193[36] = 0.0;
   out_4598508721294627193[37] = 0.0;
   out_4598508721294627193[38] = 0.0;
   out_4598508721294627193[39] = 0.0;
   out_4598508721294627193[40] = 1.0;
   out_4598508721294627193[41] = 0.0;
   out_4598508721294627193[42] = 0.0;
   out_4598508721294627193[43] = 0.0;
   out_4598508721294627193[44] = 0.0;
   out_4598508721294627193[45] = 0.0;
   out_4598508721294627193[46] = 0.0;
   out_4598508721294627193[47] = 0.0;
   out_4598508721294627193[48] = 0.0;
   out_4598508721294627193[49] = 0.0;
   out_4598508721294627193[50] = 1.0;
   out_4598508721294627193[51] = 0.0;
   out_4598508721294627193[52] = 0.0;
   out_4598508721294627193[53] = 0.0;
   out_4598508721294627193[54] = 0.0;
   out_4598508721294627193[55] = 0.0;
   out_4598508721294627193[56] = 0.0;
   out_4598508721294627193[57] = 0.0;
   out_4598508721294627193[58] = 0.0;
   out_4598508721294627193[59] = 0.0;
   out_4598508721294627193[60] = 1.0;
   out_4598508721294627193[61] = 0.0;
   out_4598508721294627193[62] = 0.0;
   out_4598508721294627193[63] = 0.0;
   out_4598508721294627193[64] = 0.0;
   out_4598508721294627193[65] = 0.0;
   out_4598508721294627193[66] = 0.0;
   out_4598508721294627193[67] = 0.0;
   out_4598508721294627193[68] = 0.0;
   out_4598508721294627193[69] = 0.0;
   out_4598508721294627193[70] = 1.0;
   out_4598508721294627193[71] = 0.0;
   out_4598508721294627193[72] = 0.0;
   out_4598508721294627193[73] = 0.0;
   out_4598508721294627193[74] = 0.0;
   out_4598508721294627193[75] = 0.0;
   out_4598508721294627193[76] = 0.0;
   out_4598508721294627193[77] = 0.0;
   out_4598508721294627193[78] = 0.0;
   out_4598508721294627193[79] = 0.0;
   out_4598508721294627193[80] = 1.0;
}
void f_fun(double *state, double dt, double *out_28274111208159881) {
   out_28274111208159881[0] = state[0];
   out_28274111208159881[1] = state[1];
   out_28274111208159881[2] = state[2];
   out_28274111208159881[3] = state[3];
   out_28274111208159881[4] = state[4];
   out_28274111208159881[5] = dt*((-state[4] + (-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])/(mass*state[4]))*state[6] - 9.8100000000000005*state[8] + stiffness_front*(-state[2] - state[3] + state[7])*state[0]/(mass*state[1]) + (-stiffness_front*state[0] - stiffness_rear*state[0])*state[5]/(mass*state[4])) + state[5];
   out_28274111208159881[6] = dt*(center_to_front*stiffness_front*(-state[2] - state[3] + state[7])*state[0]/(rotational_inertia*state[1]) + (-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])*state[5]/(rotational_inertia*state[4]) + (-pow(center_to_front, 2)*stiffness_front*state[0] - pow(center_to_rear, 2)*stiffness_rear*state[0])*state[6]/(rotational_inertia*state[4])) + state[6];
   out_28274111208159881[7] = state[7];
   out_28274111208159881[8] = state[8];
}
void F_fun(double *state, double dt, double *out_5513942380493065541) {
   out_5513942380493065541[0] = 1;
   out_5513942380493065541[1] = 0;
   out_5513942380493065541[2] = 0;
   out_5513942380493065541[3] = 0;
   out_5513942380493065541[4] = 0;
   out_5513942380493065541[5] = 0;
   out_5513942380493065541[6] = 0;
   out_5513942380493065541[7] = 0;
   out_5513942380493065541[8] = 0;
   out_5513942380493065541[9] = 0;
   out_5513942380493065541[10] = 1;
   out_5513942380493065541[11] = 0;
   out_5513942380493065541[12] = 0;
   out_5513942380493065541[13] = 0;
   out_5513942380493065541[14] = 0;
   out_5513942380493065541[15] = 0;
   out_5513942380493065541[16] = 0;
   out_5513942380493065541[17] = 0;
   out_5513942380493065541[18] = 0;
   out_5513942380493065541[19] = 0;
   out_5513942380493065541[20] = 1;
   out_5513942380493065541[21] = 0;
   out_5513942380493065541[22] = 0;
   out_5513942380493065541[23] = 0;
   out_5513942380493065541[24] = 0;
   out_5513942380493065541[25] = 0;
   out_5513942380493065541[26] = 0;
   out_5513942380493065541[27] = 0;
   out_5513942380493065541[28] = 0;
   out_5513942380493065541[29] = 0;
   out_5513942380493065541[30] = 1;
   out_5513942380493065541[31] = 0;
   out_5513942380493065541[32] = 0;
   out_5513942380493065541[33] = 0;
   out_5513942380493065541[34] = 0;
   out_5513942380493065541[35] = 0;
   out_5513942380493065541[36] = 0;
   out_5513942380493065541[37] = 0;
   out_5513942380493065541[38] = 0;
   out_5513942380493065541[39] = 0;
   out_5513942380493065541[40] = 1;
   out_5513942380493065541[41] = 0;
   out_5513942380493065541[42] = 0;
   out_5513942380493065541[43] = 0;
   out_5513942380493065541[44] = 0;
   out_5513942380493065541[45] = dt*(stiffness_front*(-state[2] - state[3] + state[7])/(mass*state[1]) + (-stiffness_front - stiffness_rear)*state[5]/(mass*state[4]) + (-center_to_front*stiffness_front + center_to_rear*stiffness_rear)*state[6]/(mass*state[4]));
   out_5513942380493065541[46] = -dt*stiffness_front*(-state[2] - state[3] + state[7])*state[0]/(mass*pow(state[1], 2));
   out_5513942380493065541[47] = -dt*stiffness_front*state[0]/(mass*state[1]);
   out_5513942380493065541[48] = -dt*stiffness_front*state[0]/(mass*state[1]);
   out_5513942380493065541[49] = dt*((-1 - (-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])/(mass*pow(state[4], 2)))*state[6] - (-stiffness_front*state[0] - stiffness_rear*state[0])*state[5]/(mass*pow(state[4], 2)));
   out_5513942380493065541[50] = dt*(-stiffness_front*state[0] - stiffness_rear*state[0])/(mass*state[4]) + 1;
   out_5513942380493065541[51] = dt*(-state[4] + (-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])/(mass*state[4]));
   out_5513942380493065541[52] = dt*stiffness_front*state[0]/(mass*state[1]);
   out_5513942380493065541[53] = -9.8100000000000005*dt;
   out_5513942380493065541[54] = dt*(center_to_front*stiffness_front*(-state[2] - state[3] + state[7])/(rotational_inertia*state[1]) + (-center_to_front*stiffness_front + center_to_rear*stiffness_rear)*state[5]/(rotational_inertia*state[4]) + (-pow(center_to_front, 2)*stiffness_front - pow(center_to_rear, 2)*stiffness_rear)*state[6]/(rotational_inertia*state[4]));
   out_5513942380493065541[55] = -center_to_front*dt*stiffness_front*(-state[2] - state[3] + state[7])*state[0]/(rotational_inertia*pow(state[1], 2));
   out_5513942380493065541[56] = -center_to_front*dt*stiffness_front*state[0]/(rotational_inertia*state[1]);
   out_5513942380493065541[57] = -center_to_front*dt*stiffness_front*state[0]/(rotational_inertia*state[1]);
   out_5513942380493065541[58] = dt*(-(-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])*state[5]/(rotational_inertia*pow(state[4], 2)) - (-pow(center_to_front, 2)*stiffness_front*state[0] - pow(center_to_rear, 2)*stiffness_rear*state[0])*state[6]/(rotational_inertia*pow(state[4], 2)));
   out_5513942380493065541[59] = dt*(-center_to_front*stiffness_front*state[0] + center_to_rear*stiffness_rear*state[0])/(rotational_inertia*state[4]);
   out_5513942380493065541[60] = dt*(-pow(center_to_front, 2)*stiffness_front*state[0] - pow(center_to_rear, 2)*stiffness_rear*state[0])/(rotational_inertia*state[4]) + 1;
   out_5513942380493065541[61] = center_to_front*dt*stiffness_front*state[0]/(rotational_inertia*state[1]);
   out_5513942380493065541[62] = 0;
   out_5513942380493065541[63] = 0;
   out_5513942380493065541[64] = 0;
   out_5513942380493065541[65] = 0;
   out_5513942380493065541[66] = 0;
   out_5513942380493065541[67] = 0;
   out_5513942380493065541[68] = 0;
   out_5513942380493065541[69] = 0;
   out_5513942380493065541[70] = 1;
   out_5513942380493065541[71] = 0;
   out_5513942380493065541[72] = 0;
   out_5513942380493065541[73] = 0;
   out_5513942380493065541[74] = 0;
   out_5513942380493065541[75] = 0;
   out_5513942380493065541[76] = 0;
   out_5513942380493065541[77] = 0;
   out_5513942380493065541[78] = 0;
   out_5513942380493065541[79] = 0;
   out_5513942380493065541[80] = 1;
}
void h_25(double *state, double *unused, double *out_3287245383722200680) {
   out_3287245383722200680[0] = state[6];
}
void H_25(double *state, double *unused, double *out_5547629643323109402) {
   out_5547629643323109402[0] = 0;
   out_5547629643323109402[1] = 0;
   out_5547629643323109402[2] = 0;
   out_5547629643323109402[3] = 0;
   out_5547629643323109402[4] = 0;
   out_5547629643323109402[5] = 0;
   out_5547629643323109402[6] = 1;
   out_5547629643323109402[7] = 0;
   out_5547629643323109402[8] = 0;
}
void h_24(double *state, double *unused, double *out_6099662554392461824) {
   out_6099662554392461824[0] = state[4];
   out_6099662554392461824[1] = state[5];
}
void H_24(double *state, double *unused, double *out_3671049244317246989) {
   out_3671049244317246989[0] = 0;
   out_3671049244317246989[1] = 0;
   out_3671049244317246989[2] = 0;
   out_3671049244317246989[3] = 0;
   out_3671049244317246989[4] = 1;
   out_3671049244317246989[5] = 0;
   out_3671049244317246989[6] = 0;
   out_3671049244317246989[7] = 0;
   out_3671049244317246989[8] = 0;
   out_3671049244317246989[9] = 0;
   out_3671049244317246989[10] = 0;
   out_3671049244317246989[11] = 0;
   out_3671049244317246989[12] = 0;
   out_3671049244317246989[13] = 0;
   out_3671049244317246989[14] = 1;
   out_3671049244317246989[15] = 0;
   out_3671049244317246989[16] = 0;
   out_3671049244317246989[17] = 0;
}
void h_30(double *state, double *unused, double *out_7396233433166678495) {
   out_7396233433166678495[0] = state[4];
}
void H_30(double *state, double *unused, double *out_1019933313195501204) {
   out_1019933313195501204[0] = 0;
   out_1019933313195501204[1] = 0;
   out_1019933313195501204[2] = 0;
   out_1019933313195501204[3] = 0;
   out_1019933313195501204[4] = 1;
   out_1019933313195501204[5] = 0;
   out_1019933313195501204[6] = 0;
   out_1019933313195501204[7] = 0;
   out_1019933313195501204[8] = 0;
}
void h_26(double *state, double *unused, double *out_2329815914448335772) {
   out_2329815914448335772[0] = state[7];
}
void H_26(double *state, double *unused, double *out_1806126324449053178) {
   out_1806126324449053178[0] = 0;
   out_1806126324449053178[1] = 0;
   out_1806126324449053178[2] = 0;
   out_1806126324449053178[3] = 0;
   out_1806126324449053178[4] = 0;
   out_1806126324449053178[5] = 0;
   out_1806126324449053178[6] = 0;
   out_1806126324449053178[7] = 1;
   out_1806126324449053178[8] = 0;
}
void h_27(double *state, double *unused, double *out_5891650704530898331) {
   out_5891650704530898331[0] = state[3];
}
void H_27(double *state, double *unused, double *out_3243527384379444421) {
   out_3243527384379444421[0] = 0;
   out_3243527384379444421[1] = 0;
   out_3243527384379444421[2] = 0;
   out_3243527384379444421[3] = 1;
   out_3243527384379444421[4] = 0;
   out_3243527384379444421[5] = 0;
   out_3243527384379444421[6] = 0;
   out_3243527384379444421[7] = 0;
   out_3243527384379444421[8] = 0;
}
void h_29(double *state, double *unused, double *out_6048837372882027476) {
   out_6048837372882027476[0] = state[1];
}
void H_29(double *state, double *unused, double *out_1530164657509893388) {
   out_1530164657509893388[0] = 0;
   out_1530164657509893388[1] = 1;
   out_1530164657509893388[2] = 0;
   out_1530164657509893388[3] = 0;
   out_1530164657509893388[4] = 0;
   out_1530164657509893388[5] = 0;
   out_1530164657509893388[6] = 0;
   out_1530164657509893388[7] = 0;
   out_1530164657509893388[8] = 0;
}
void h_28(double *state, double *unused, double *out_8928436755975231016) {
   out_8928436755975231016[0] = state[0];
}
void H_28(double *state, double *unused, double *out_3552234359559637186) {
   out_3552234359559637186[0] = 1;
   out_3552234359559637186[1] = 0;
   out_3552234359559637186[2] = 0;
   out_3552234359559637186[3] = 0;
   out_3552234359559637186[4] = 0;
   out_3552234359559637186[5] = 0;
   out_3552234359559637186[6] = 0;
   out_3552234359559637186[7] = 0;
   out_3552234359559637186[8] = 0;
}
void h_31(double *state, double *unused, double *out_7278226039233301751) {
   out_7278226039233301751[0] = state[8];
}
void H_31(double *state, double *unused, double *out_1179918222215701702) {
   out_1179918222215701702[0] = 0;
   out_1179918222215701702[1] = 0;
   out_1179918222215701702[2] = 0;
   out_1179918222215701702[3] = 0;
   out_1179918222215701702[4] = 0;
   out_1179918222215701702[5] = 0;
   out_1179918222215701702[6] = 0;
   out_1179918222215701702[7] = 0;
   out_1179918222215701702[8] = 1;
}
#include <eigen3/Eigen/Dense>
#include <iostream>

typedef Eigen::Matrix<double, DIM, DIM, Eigen::RowMajor> DDM;
typedef Eigen::Matrix<double, EDIM, EDIM, Eigen::RowMajor> EEM;
typedef Eigen::Matrix<double, DIM, EDIM, Eigen::RowMajor> DEM;

void predict(double *in_x, double *in_P, double *in_Q, double dt) {
  typedef Eigen::Matrix<double, MEDIM, MEDIM, Eigen::RowMajor> RRM;

  double nx[DIM] = {0};
  double in_F[EDIM*EDIM] = {0};

  // functions from sympy
  f_fun(in_x, dt, nx);
  F_fun(in_x, dt, in_F);


  EEM F(in_F);
  EEM P(in_P);
  EEM Q(in_Q);

  RRM F_main = F.topLeftCorner(MEDIM, MEDIM);
  P.topLeftCorner(MEDIM, MEDIM) = (F_main * P.topLeftCorner(MEDIM, MEDIM)) * F_main.transpose();
  P.topRightCorner(MEDIM, EDIM - MEDIM) = F_main * P.topRightCorner(MEDIM, EDIM - MEDIM);
  P.bottomLeftCorner(EDIM - MEDIM, MEDIM) = P.bottomLeftCorner(EDIM - MEDIM, MEDIM) * F_main.transpose();

  P = P + dt*Q;

  // copy out state
  memcpy(in_x, nx, DIM * sizeof(double));
  memcpy(in_P, P.data(), EDIM * EDIM * sizeof(double));
}

// note: extra_args dim only correct when null space projecting
// otherwise 1
template <int ZDIM, int EADIM, bool MAHA_TEST>
void update(double *in_x, double *in_P, Hfun h_fun, Hfun H_fun, Hfun Hea_fun, double *in_z, double *in_R, double *in_ea, double MAHA_THRESHOLD) {
  typedef Eigen::Matrix<double, ZDIM, ZDIM, Eigen::RowMajor> ZZM;
  typedef Eigen::Matrix<double, ZDIM, DIM, Eigen::RowMajor> ZDM;
  typedef Eigen::Matrix<double, Eigen::Dynamic, EDIM, Eigen::RowMajor> XEM;
  //typedef Eigen::Matrix<double, EDIM, ZDIM, Eigen::RowMajor> EZM;
  typedef Eigen::Matrix<double, Eigen::Dynamic, 1> X1M;
  typedef Eigen::Matrix<double, Eigen::Dynamic, Eigen::Dynamic, Eigen::RowMajor> XXM;

  double in_hx[ZDIM] = {0};
  double in_H[ZDIM * DIM] = {0};
  double in_H_mod[EDIM * DIM] = {0};
  double delta_x[EDIM] = {0};
  double x_new[DIM] = {0};


  // state x, P
  Eigen::Matrix<double, ZDIM, 1> z(in_z);
  EEM P(in_P);
  ZZM pre_R(in_R);

  // functions from sympy
  h_fun(in_x, in_ea, in_hx);
  H_fun(in_x, in_ea, in_H);
  ZDM pre_H(in_H);

  // get y (y = z - hx)
  Eigen::Matrix<double, ZDIM, 1> pre_y(in_hx); pre_y = z - pre_y;
  X1M y; XXM H; XXM R;
  if (Hea_fun){
    typedef Eigen::Matrix<double, ZDIM, EADIM, Eigen::RowMajor> ZAM;
    double in_Hea[ZDIM * EADIM] = {0};
    Hea_fun(in_x, in_ea, in_Hea);
    ZAM Hea(in_Hea);
    XXM A = Hea.transpose().fullPivLu().kernel();


    y = A.transpose() * pre_y;
    H = A.transpose() * pre_H;
    R = A.transpose() * pre_R * A;
  } else {
    y = pre_y;
    H = pre_H;
    R = pre_R;
  }
  // get modified H
  H_mod_fun(in_x, in_H_mod);
  DEM H_mod(in_H_mod);
  XEM H_err = H * H_mod;

  // Do mahalobis distance test
  if (MAHA_TEST){
    XXM a = (H_err * P * H_err.transpose() + R).inverse();
    double maha_dist = y.transpose() * a * y;
    if (maha_dist > MAHA_THRESHOLD){
      R = 1.0e16 * R;
    }
  }

  // Outlier resilient weighting
  double weight = 1;//(1.5)/(1 + y.squaredNorm()/R.sum());

  // kalman gains and I_KH
  XXM S = ((H_err * P) * H_err.transpose()) + R/weight;
  XEM KT = S.fullPivLu().solve(H_err * P.transpose());
  //EZM K = KT.transpose(); TODO: WHY DOES THIS NOT COMPILE?
  //EZM K = S.fullPivLu().solve(H_err * P.transpose()).transpose();
  //std::cout << "Here is the matrix rot:\n" << K << std::endl;
  EEM I_KH = Eigen::Matrix<double, EDIM, EDIM>::Identity() - (KT.transpose() * H_err);

  // update state by injecting dx
  Eigen::Matrix<double, EDIM, 1> dx(delta_x);
  dx  = (KT.transpose() * y);
  memcpy(delta_x, dx.data(), EDIM * sizeof(double));
  err_fun(in_x, delta_x, x_new);
  Eigen::Matrix<double, DIM, 1> x(x_new);

  // update cov
  P = ((I_KH * P) * I_KH.transpose()) + ((KT.transpose() * R) * KT);

  // copy out state
  memcpy(in_x, x.data(), DIM * sizeof(double));
  memcpy(in_P, P.data(), EDIM * EDIM * sizeof(double));
  memcpy(in_z, y.data(), y.rows() * sizeof(double));
}




}
extern "C" {

void car_update_25(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_25, H_25, NULL, in_z, in_R, in_ea, MAHA_THRESH_25);
}
void car_update_24(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<2, 3, 0>(in_x, in_P, h_24, H_24, NULL, in_z, in_R, in_ea, MAHA_THRESH_24);
}
void car_update_30(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_30, H_30, NULL, in_z, in_R, in_ea, MAHA_THRESH_30);
}
void car_update_26(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_26, H_26, NULL, in_z, in_R, in_ea, MAHA_THRESH_26);
}
void car_update_27(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_27, H_27, NULL, in_z, in_R, in_ea, MAHA_THRESH_27);
}
void car_update_29(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_29, H_29, NULL, in_z, in_R, in_ea, MAHA_THRESH_29);
}
void car_update_28(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_28, H_28, NULL, in_z, in_R, in_ea, MAHA_THRESH_28);
}
void car_update_31(double *in_x, double *in_P, double *in_z, double *in_R, double *in_ea) {
  update<1, 3, 0>(in_x, in_P, h_31, H_31, NULL, in_z, in_R, in_ea, MAHA_THRESH_31);
}
void car_err_fun(double *nom_x, double *delta_x, double *out_8649753610940716592) {
  err_fun(nom_x, delta_x, out_8649753610940716592);
}
void car_inv_err_fun(double *nom_x, double *true_x, double *out_1593322695370645585) {
  inv_err_fun(nom_x, true_x, out_1593322695370645585);
}
void car_H_mod_fun(double *state, double *out_4598508721294627193) {
  H_mod_fun(state, out_4598508721294627193);
}
void car_f_fun(double *state, double dt, double *out_28274111208159881) {
  f_fun(state,  dt, out_28274111208159881);
}
void car_F_fun(double *state, double dt, double *out_5513942380493065541) {
  F_fun(state,  dt, out_5513942380493065541);
}
void car_h_25(double *state, double *unused, double *out_3287245383722200680) {
  h_25(state, unused, out_3287245383722200680);
}
void car_H_25(double *state, double *unused, double *out_5547629643323109402) {
  H_25(state, unused, out_5547629643323109402);
}
void car_h_24(double *state, double *unused, double *out_6099662554392461824) {
  h_24(state, unused, out_6099662554392461824);
}
void car_H_24(double *state, double *unused, double *out_3671049244317246989) {
  H_24(state, unused, out_3671049244317246989);
}
void car_h_30(double *state, double *unused, double *out_7396233433166678495) {
  h_30(state, unused, out_7396233433166678495);
}
void car_H_30(double *state, double *unused, double *out_1019933313195501204) {
  H_30(state, unused, out_1019933313195501204);
}
void car_h_26(double *state, double *unused, double *out_2329815914448335772) {
  h_26(state, unused, out_2329815914448335772);
}
void car_H_26(double *state, double *unused, double *out_1806126324449053178) {
  H_26(state, unused, out_1806126324449053178);
}
void car_h_27(double *state, double *unused, double *out_5891650704530898331) {
  h_27(state, unused, out_5891650704530898331);
}
void car_H_27(double *state, double *unused, double *out_3243527384379444421) {
  H_27(state, unused, out_3243527384379444421);
}
void car_h_29(double *state, double *unused, double *out_6048837372882027476) {
  h_29(state, unused, out_6048837372882027476);
}
void car_H_29(double *state, double *unused, double *out_1530164657509893388) {
  H_29(state, unused, out_1530164657509893388);
}
void car_h_28(double *state, double *unused, double *out_8928436755975231016) {
  h_28(state, unused, out_8928436755975231016);
}
void car_H_28(double *state, double *unused, double *out_3552234359559637186) {
  H_28(state, unused, out_3552234359559637186);
}
void car_h_31(double *state, double *unused, double *out_7278226039233301751) {
  h_31(state, unused, out_7278226039233301751);
}
void car_H_31(double *state, double *unused, double *out_1179918222215701702) {
  H_31(state, unused, out_1179918222215701702);
}
void car_predict(double *in_x, double *in_P, double *in_Q, double dt) {
  predict(in_x, in_P, in_Q, dt);
}
void car_set_mass(double x) {
  set_mass(x);
}
void car_set_rotational_inertia(double x) {
  set_rotational_inertia(x);
}
void car_set_center_to_front(double x) {
  set_center_to_front(x);
}
void car_set_center_to_rear(double x) {
  set_center_to_rear(x);
}
void car_set_stiffness_front(double x) {
  set_stiffness_front(x);
}
void car_set_stiffness_rear(double x) {
  set_stiffness_rear(x);
}
}

const EKF car = {
  .name = "car",
  .kinds = { 25, 24, 30, 26, 27, 29, 28, 31 },
  .feature_kinds = {  },
  .f_fun = car_f_fun,
  .F_fun = car_F_fun,
  .err_fun = car_err_fun,
  .inv_err_fun = car_inv_err_fun,
  .H_mod_fun = car_H_mod_fun,
  .predict = car_predict,
  .hs = {
    { 25, car_h_25 },
    { 24, car_h_24 },
    { 30, car_h_30 },
    { 26, car_h_26 },
    { 27, car_h_27 },
    { 29, car_h_29 },
    { 28, car_h_28 },
    { 31, car_h_31 },
  },
  .Hs = {
    { 25, car_H_25 },
    { 24, car_H_24 },
    { 30, car_H_30 },
    { 26, car_H_26 },
    { 27, car_H_27 },
    { 29, car_H_29 },
    { 28, car_H_28 },
    { 31, car_H_31 },
  },
  .updates = {
    { 25, car_update_25 },
    { 24, car_update_24 },
    { 30, car_update_30 },
    { 26, car_update_26 },
    { 27, car_update_27 },
    { 29, car_update_29 },
    { 28, car_update_28 },
    { 31, car_update_31 },
  },
  .Hes = {
  },
  .sets = {
    { "mass", car_set_mass },
    { "rotational_inertia", car_set_rotational_inertia },
    { "center_to_front", car_set_center_to_front },
    { "center_to_rear", car_set_center_to_rear },
    { "stiffness_front", car_set_stiffness_front },
    { "stiffness_rear", car_set_stiffness_rear },
  },
  .extra_routines = {
  },
};

ekf_lib_init(car)
