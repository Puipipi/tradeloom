package com.tradeloom.enterprise;

import android.content.Context;
import android.graphics.*;
import android.graphics.drawable.GradientDrawable;
import android.graphics.drawable.RippleDrawable;
import android.content.res.ColorStateList;
import android.view.*;
import android.widget.*;

/** Native components; dimensions and hit areas use dp and text uses sp. */
final class LoomUI {
    static final int PAPER=0xfff2f6f4, WHITE=0xffffffff, INK=0xff112f33, MUTE=0xff516668,
        TEAL=0xff08675d, DEEP=0xff0a3437, MINT=0xffa6efd9, SOFT=0xffe0f0ea, LINE=0xffd4e3de, RUST=0xff96422a;
    static final int MATCH=ViewGroup.LayoutParams.MATCH_PARENT, WRAP=ViewGroup.LayoutParams.WRAP_CONTENT;
    final Context c;
    LoomUI(Context c){this.c=c;}
    int dp(int n){return Math.round(n*c.getResources().getDisplayMetrics().density);}
    void pad(View v,int x,int y){v.setPadding(dp(x),dp(y),dp(x),dp(y));}
    LinearLayout col(){LinearLayout l=new LinearLayout(c);l.setOrientation(LinearLayout.VERTICAL);return l;}
    LinearLayout row(){LinearLayout l=new LinearLayout(c);l.setGravity(Gravity.CENTER_VERTICAL);return l;}
    LinearLayout.LayoutParams lp(int w,int h,int margin) {
        LinearLayout.LayoutParams p=new LinearLayout.LayoutParams(w,h);p.topMargin=dp(margin);return p;
    }
    <T extends View> T add(LinearLayout group,T v,int gap) {
        group.addView(v,lp(MATCH,WRAP,gap));return v;
    }
    <T extends View> T flex(LinearLayout group,T v) {
        group.addView(v,new LinearLayout.LayoutParams(0,WRAP,1f));return v;
    }
    TextView text(String s,int size,int color,boolean bold){
        TextView t=new TextView(c);
        t.setText(s);t.setTextSize(size);t.setTextColor(color);
        t.setLineSpacing(dp(2),1.05f);
        if(bold)t.setTypeface(Typeface.DEFAULT,Typeface.BOLD);
        return t;
    }
    GradientDrawable rounded(int color,int r,int border){
        GradientDrawable d=new GradientDrawable();
        d.setColor(color);d.setCornerRadius(dp(r));
        if(border!=0)d.setStroke(dp(1),border);
        return d;
    }
    void touch(View v,int bg,int r,Runnable run) {
        v.setClickable(true);v.setFocusable(true);
        v.setBackground(new RippleDrawable(ColorStateList.valueOf(bg==TEAL?0x45ffffff:0x2009675d),
                rounded(bg,r,0),rounded(WHITE,r,0)));
        v.setOnClickListener(clicked->run.run());
    }
    Button button(String s,boolean primary,Runnable run) {
        Button b=new Button(c);
        b.setAllCaps(false);b.setText(s);b.setTextSize(15);b.setLetterSpacing(0);
        b.setTypeface(Typeface.DEFAULT,Typeface.BOLD);b.setTextColor(primary?WHITE:TEAL);
        b.setStateListAnimator(null);b.setGravity(Gravity.CENTER);b.setMinimumWidth(0);b.setMinWidth(0);
        b.setMinHeight(dp(50));b.setMinimumHeight(dp(50));touch(b,primary?TEAL:SOFT,14,run);pad(b,10,9);
        return b;
    }
    LinearLayout card(LinearLayout p,int gap) {
        LinearLayout box=add(p,col(),gap);box.setBackground(rounded(WHITE,22,LINE));pad(box,19,18);return box;
    }
    void action(LinearLayout parent,String glyph,String name,String detail,Runnable run) {
        LinearLayout r=add(parent,row(),8);touch(r,WHITE,17,run);pad(r,14,13);
        TextView symbol=text(glyph,18,TEAL,true);symbol.setGravity(Gravity.CENTER);symbol.setBackground(rounded(SOFT,13,0));
        symbol.setImportantForAccessibility(View.IMPORTANT_FOR_ACCESSIBILITY_NO);
        r.addView(symbol,dp(42),dp(42));
        LinearLayout info=flex(r,col());pad(info,12,0);
        add(info,text(name,16,INK,true),0);
        add(info,text(detail,13,MUTE,false),3);
        r.addView(text("›",26,TEAL,false));
        r.setContentDescription(name+"，"+detail);
    }
    // Three interleaved threads echo the launcher mark, clipped within the brand panel.
    final class Banner extends LinearLayout {
        final Paint brush=new Paint(Paint.ANTI_ALIAS_FLAG);
        final Path line=new Path();
        Banner(String title,String detail) {
            super(c);setOrientation(VERTICAL);setWillNotDraw(false);
            setBackground(rounded(DEEP,24,0));setClipToOutline(true);pad(this,21,21);
            LinearLayout brand=add(this,row(),0);
            ImageView mark=new ImageView(c);mark.setImageResource(R.drawable.loom);
            brand.addView(mark,dp(42),dp(42));
            TextView label=text("TradeLoom",17,MINT,true);label.setLetterSpacing(.025f);
            brand.addView(label);
            TextView heading=add(this,text(title,25,WHITE,true),16);
            heading.setAccessibilityLiveRegion(View.ACCESSIBILITY_LIVE_REGION_POLITE);
            add(this,text(detail,14,0xffc7e1dc,false),6);
        }
        @Override protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            brush.setStyle(Paint.Style.STROKE);brush.setStrokeWidth(dp(5));
            float w=getWidth(), h=getHeight();
            for(int i=0;i<10;i++){
                line.reset();line.moveTo(w-dp(135)+i*dp(11),-dp(6));
                line.cubicTo(w-dp(120)+i*dp(11),h*.38f,w+dp(42)-dp(9)*i,h*.18f,w+dp(12),h*.72f+i*dp(9));
                brush.setColor(i%3==0?0x338becce:0x156eceb2);
                canvas.drawPath(line,brush);
            }
        }
    }
}
