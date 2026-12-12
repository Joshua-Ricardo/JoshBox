/* Measures the Phoenix factory-address candidate set (docs/SETUP_TOOL.md). Local analysis
   of the GPL-3.0 PhoenixDVR generator; builds nothing for the box. cc -O2. */
#include <stdio.h>
#include <string.h>
#include <stdlib.h>
static unsigned st[31]; static int fi,ri;
static unsigned nxt(){unsigned s=st[fi]+st[ri];st[fi]=s;if(++fi==31)fi=0;if(++ri==31)ri=0;return s>>1;}
static void init(unsigned seed){long w=seed?seed:1;st[0]=(unsigned)w;for(int i=1;i<31;i++){w=(16807*w)%2147483647;st[i]=(unsigned)w;}fi=3;ri=0;for(int i=0;i<310;i++)nxt();}
int main(){
  static unsigned char seen[1<<24];
  long distinct=0;
  unsigned first[6];
  for(unsigned seed=0;seed<1000000;seed++){
    init(seed);unsigned a,b,c;
    do{a=nxt()%254;b=nxt()%254;c=nxt()%254;}while((a|b)==0||c==0);
    unsigned key=(a<<16)|(b<<8)|c;
    if(!seen[key]){seen[key]=1;distinct++;}
    if(seed<6)first[seed]=key;
  }
  printf("distinct candidate addresses from seeds 0..999999: %ld\n",distinct);
  printf("full 10.x range size: %d\n",(254*254-1)*253);
  for(int i=0;i<6;i++)printf("  seed %d -> 10.%u.%u.%u\n",i,(first[i]>>16)&255,(first[i]>>8)&255,first[i]&255);
  // how many seeds until address repeats (cycle/density near low seeds)
  return 0;
}
