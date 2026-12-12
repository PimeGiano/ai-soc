#include <stddef.h>
void mm(const float *x, const float *w, float *y, int m, int k, int n) {
  for (int ii=0; ii<m; ii+=4) {
    int rows=(m-ii<4 ? m-ii : 4);
    for (int jj=0; jj<n; jj+=32) {
      int cols=(n-jj<32 ? n-jj : 32);
      float a[32]={0},b[32]={0},c[32]={0},d[32]={0};
      const float *x0=x+(size_t)ii*k,*x1=x0+(rows>1?k:0),*x2=x0+(rows>2?2*k:0),*x3=x0+(rows>3?3*k:0);
      for (int h=0; h<k; h++) {
        const float *v=w+(size_t)h*n+jj;
        if (cols==32) {
          for (int j=0; j<32; j++) {
            a[j]+=x0[h]*v[j]; b[j]+=x1[h]*v[j]; c[j]+=x2[h]*v[j]; d[j]+=x3[h]*v[j];
          }
        } else {
          for (int j=0; j<cols; j++) {
            a[j]+=x0[h]*v[j]; b[j]+=x1[h]*v[j]; c[j]+=x2[h]*v[j]; d[j]+=x3[h]*v[j];
          }
        }
      }
      const float *src[4]={a,b,c,d};
      for (int r=0; r<rows; r++)
        for (int j=0; j<cols; j++) y[(size_t)(ii+r)*n+jj+j]=src[r][j];
    }
  }
}
