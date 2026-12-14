// Exact integer weights for all non-ties. Replay the original float operations at half values.
#include <arm_neon.h>
#include <math.h>
#include <stddef.h>
#include <stdint.h>
typedef struct { int offset; uint8_t map[16]; float a[16],b[16]; } Taps;
static inline void row(const uint8_t *p,float *d,const Taps *t,int c){
  for(int i=0;i<640;i+=16,t++){
    uint8x16x3_t q=vld1q_u8_x3(p+t->offset);
    uint8x16_t idx=vld1q_u8(t->map);
    uint8x16_t x=vqtbl3q_u8(q,idx);
    uint8x16_t y=vqtbl3q_u8(q,vaddq_u8(idx,vdupq_n_u8(c)));
    uint8x16_t z=vqtbl3q_u8(q,vaddq_u8(idx,vdupq_n_u8(2*c)));
    #define CONV(v,l,h) vcvtq_f32_u32(vmovl_u16(vget_##h##_u16(vmovl_u8(vget_##l##_u8(v)))))
    #define STEP(j,l,h) do { \
      float32x4_t f=vmulq_f32(CONV(x,l,h),vld1q_f32(t->a+j)); \
      f=vfmaq_n_f32(f,CONV(y,l,h),10.f/21.f); \
      vst1q_f32(d+i+j,vfmaq_f32(f,CONV(z,l,h),vld1q_f32(t->b+j))); \
    }while(0)
    STEP(0,low,low);STEP(4,low,high);STEP(8,high,low);STEP(12,high,high);
    #undef STEP
    #undef CONV
  }
}
static int layout(Taps *t,int c){
  for(int i=0;i<640;i+=16,t++){
    t->offset=i*21/10-4;
    if(t->offset<0)t->offset=0;
    if(t->offset>1296)t->offset=1296;
    for(int j=0;j<16;j++){
      int k=(i+j)/c, phase=k%10;
      int pos=(k/10*21+phase*2)*c+j%c-t->offset;
      if(pos<0||pos+2*c>=48)return -1;
      t->map[j]=(uint8_t)pos;
      t->a[j]=(10-phase)/21.f;
      t->b[j]=(phase+1)/21.f;
    }
  }
  return 0;
}
static int tail(const uint8_t *src,size_t stride,uint8_t *dst,int c,int from,const Taps *table){
  float ring[4][640];
  int next=from*380/181;
  for(int y=from;y<362/c;y++){
    int a=y*380,b=a+380,first=a/181,last=(b-1)/181;
    if(last-first!=2 && last-first!=3)return -1;
    while(next<=last){
      row(src+stride*next,ring[next%4],table,c);
      next++;
    }
    const float *p=ring[first%4],*q=ring[(first+1)%4],*r=ring[(first+2)%4],*s=ring[last%4];
    float w0=((first+1)*181-a)/380.f,w1=181.f/380.f,wlast=(b-last*181)/380.f;
    float w2=last-first==2?wlast:w1;
    for(int i=0;i<640;i+=16){
      #define VERT(j) vfmaq_n_f32(vfmaq_n_f32(vmulq_n_f32(vld1q_f32(p+i+j),w0),vld1q_f32(q+i+j),w1),vld1q_f32(r+i+j),w2)
      float32x4_t a0=VERT(0),a1=VERT(4),a2=VERT(8),a3=VERT(12);
      #undef VERT
      if(last-first==3){
        a0=vfmaq_n_f32(a0,vld1q_f32(s+i),wlast);
        a1=vfmaq_n_f32(a1,vld1q_f32(s+i+4),wlast);
        a2=vfmaq_n_f32(a2,vld1q_f32(s+i+8),wlast);
        a3=vfmaq_n_f32(a3,vld1q_f32(s+i+12),wlast);
      }
      uint16x8_t low=vmovn_high_u32(vmovn_u32(vcvtnq_u32_f32(a0)),vcvtnq_u32_f32(a1));
      uint16x8_t high=vmovn_high_u32(vmovn_u32(vcvtnq_u32_f32(a2)),vcvtnq_u32_f32(a3));
      vst1q_u8(dst+y*640+i,vmovn_high_u16(vmovn_u16(low),high));
    }
  }
  return 0;
}
typedef struct { int off; uint8_t ix[16],a[16],b[16]; } Weights;
static inline void weighted(const uint8_t *p,uint16_t *d,const Weights *t,int c){
 for(int i=0;i<640;i+=16,t++){
  uint8x16x3_t q=vld1q_u8_x3(p+t->off);
  uint8x16_t j=vld1q_u8(t->ix),a=vld1q_u8(t->a),b=vld1q_u8(t->b);
  uint8x16_t x=vqtbl3q_u8(q,j),y=vqtbl3q_u8(q,vaddq_u8(j,vdupq_n_u8(c))),z=vqtbl3q_u8(q,vaddq_u8(j,vdupq_n_u8(2*c)));
  uint8x16_t ten=vdupq_n_u8(10);
  uint16x8_t lo=vmull_u8(vget_low_u8(x),vget_low_u8(a)),hi=vmull_high_u8(x,a);
  lo=vmlal_u8(lo,vget_low_u8(y),vget_low_u8(ten));hi=vmlal_high_u8(hi,y,ten);
  vst1q_u16(d+i,vmlal_u8(lo,vget_low_u8(z),vget_low_u8(b)));
  vst1q_u16(d+i+8,vmlal_high_u8(hi,z,b));
 }
}
static uint8_t tie(const uint8_t *src,size_t stride,int c,int i,int y){
 int k=i/c,j=k%10,index=(k/10*21+2*j)*c+i%c;
 int a=y*380,b=a+380;
 float acc=0;
 for(int r=a/181;r*181<b;r++){
  const uint8_t *u=src+stride*r+index;
  float v=fmaf(u[2*c],(j+1)/21.f,fmaf(u[c],10.f/21.f,u[0]*((10-j)/21.f)));
  int end=(r+1)*181;
  float w=((end<b?end:b)-(r*181>a?r*181:a))/380.f;
  acc=fmaf(v,w,acc);
 }
 return (uint8_t)nearbyintf(acc);
}
static int plane(const uint8_t *src,size_t stride,uint8_t *dst,int c){
 Weights table[40];
 for(int i=0;i<640;i+=16){
  Weights *t=table+i/16;
  t->off=i*21/10-4;
  if(t->off<0)t->off=0;
  if(t->off>1296)t->off=1296;
  for(int j=0;j<16;j++){
   int k=(i+j)/c,phase=k%10,pos=(k/10*21+phase*2)*c+j%c-t->off;
   if(pos<0||pos+2*c>=48)return -1;
   t->ix[j]=pos;t->a[j]=10-phase;t->b[j]=phase+1;
  }
 }
 int budget=320/c;
 uint16_t ring[4][640];
 int next=0;
 for(int y=0;y<362/c;y++){
  int a=y*380,b=a+380,first=a/181,last=(b-1)/181;
  while(next<=last){weighted(src+stride*next,ring[next%4],table,c);next++;}
  const uint16_t *p=ring[first%4],*q=ring[(first+1)%4],*r=ring[(first+2)%4],*s=ring[last%4];
  uint16_t w0=(first+1)*181-a,wlast=b-last*181,w2=last-first==2?wlast:181;
  for(int i=0;i<640;i+=8){
   #define SUM(j) vmlal_n_u16(vmlal_n_u16(vmull_n_u16(vld1_u16(p+i+j),w0),vld1_u16(q+i+j),181),vld1_u16(r+i+j),w2)
   uint32x4_t u=SUM(0),v=SUM(4);
   #undef SUM
   if(last-first==3){u=vmlal_n_u16(u,vld1_u16(s+i),wlast);v=vmlal_n_u16(v,vld1_u16(s+i+4),wlast);}
   // proof1670.py exhaustively checks numerator range and exact tie identification.
   int32x4_t one=vdupq_n_s32(1);
   uint32x4_t x=vreinterpretq_u32_s32(vqrdmulhq_n_s32(vaddq_s32(vreinterpretq_s32_u32(u),one),269108));
   uint32x4_t z=vreinterpretq_u32_s32(vqrdmulhq_n_s32(vaddq_s32(vreinterpretq_s32_u32(v),one),269108));
   uint16x8_t out=vmovn_high_u32(vmovn_u32(x),z);
   vst1_u8(dst+y*640+i,vmovn_u16(out));
   uint32x4_t rem=vmaxq_u32(vabdq_u32(u,vmulq_n_u32(x,7980)),vabdq_u32(v,vmulq_n_u32(z,7980)));
   if(vmaxvq_u32(rem)==3990){
    if(--budget==0){
     Taps fallback[40];
     if(layout(fallback,c))return -1;
     return tail(src,stride,dst,c,y,fallback);
    }
    uint32_t nums[8];vst1q_u32(nums,u);vst1q_u32(nums+4,v);
    for(int j=0;j<8;j++)if(nums[j]%7980==3990)dst[y*640+i+j]=tie(src,stride,c,i+j,y);
   }
  }
 }
 return 0;
}
int exact_area(const uint8_t *y,size_t ys,const uint8_t *uv,size_t us,uint8_t *out){
 if(!y||!uv||!out||ys<1344||us<1344||ys>16384||us>16384)return -1;
 return plane(y,ys,out,1)||plane(uv,us,out+362*640,2)?-1:0;
}
