#include <arm_neon.h>
#include <stdint.h>
#include <stddef.h>
#include <string.h>
int exact_area(const uint8_t *,size_t,const uint8_t *,size_t,uint8_t *);
int encode1814(const uint8_t *y,size_t ys,const uint8_t *uv,size_t us,uint8_t *scratch,size_t bytes,uint8_t *out,size_t size) {
  if(!out || bytes!=543*640 || size!=6*192*320 || exact_area(y,ys,uv,us,scratch)) return -1;
  for(int p=0;p<3;p++) {
    uint8_t *lo=out+p*2*192*320,*hi=lo+192*320;
    for(int j=0;j<181;j++){
      const uint8_t *row=scratch+640*(p==2 ? 362+j : 2*j+p);
      for(int x=0;x<320;x+=16){
        uint8x16x2_t pair=vld2q_u8(row+2*x);
        vst1q_u8(lo+320*j+x,pair.val[0]);
        vst1q_u8(hi+320*j+x,pair.val[1]);
      }
    }
    memset(lo+181*320,p==2?128:114,11*320);
    memset(hi+181*320,p==2?128:114,11*320);
  }
  return 0;
}
