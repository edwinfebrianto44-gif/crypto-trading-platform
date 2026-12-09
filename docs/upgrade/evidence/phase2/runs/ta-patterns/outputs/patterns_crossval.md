# Own numpy patterns vs TA-Lib 0.8.4 (bars >= 12)

## BTCUSDT 1h (1464 bars)
- CDLDOJI talib=245 own=245 disagree=0; CDLSPINNINGTOP talib=356 own=356 disagree=0; CDLHAMMER talib=42 own=42 disagree=0; CDLHANGINGMAN talib=22 own=22 disagree=0; CDLSHOOTINGSTAR talib=4 own=4 disagree=0; CDLINVERTEDHAMMER talib=3 own=3 disagree=0; CDLENGULFING talib=301 own=301 disagree=0; CDLPIERCING talib=0 own=0 disagree=0; CDL3BLACKCROWS talib=0 own=0 disagree=0; CDLMORNINGSTAR talib=6 own=6 disagree=0; CDLEVENINGSTAR talib=5 own=5 disagree=0; CDLDARKCLOUDCOVER talib=0 own=0 disagree=0; 3WS_SIMPLIFIED talib=2 own=5 disagree=3; RF3_SIMPLIFIED talib=0 own=5 disagree=5
- inside bar own=264 vs pandas-ta-classic cdl_inside=264 disagree=0
- outside bar own=159; tweezer bottom=65, tweezer top=63 (tol 0.05 x ATR14)
- gaps: open != prev close on 45.9% of bars; |gap| > 0.1 ATR on 0.00%; median |gap|/ATR = 0.0000
- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw=42, with prior down=28; Hanging Man raw=22, with prior up=9; same bar both=2

## ETHUSDT 1h (720 bars)
- CDLDOJI talib=131 own=131 disagree=0; CDLSPINNINGTOP talib=172 own=172 disagree=0; CDLHAMMER talib=31 own=31 disagree=0; CDLHANGINGMAN talib=10 own=10 disagree=0; CDLSHOOTINGSTAR talib=5 own=5 disagree=0; CDLINVERTEDHAMMER talib=4 own=4 disagree=0; CDLENGULFING talib=140 own=140 disagree=0; CDLPIERCING talib=0 own=0 disagree=0; CDL3BLACKCROWS talib=0 own=0 disagree=0; CDLMORNINGSTAR talib=4 own=4 disagree=0; CDLEVENINGSTAR talib=0 own=0 disagree=0; CDLDARKCLOUDCOVER talib=0 own=0 disagree=0; 3WS_SIMPLIFIED talib=0 own=1 disagree=1; RF3_SIMPLIFIED talib=0 own=0 disagree=0
- inside bar own=144 vs pandas-ta-classic cdl_inside=144 disagree=0
- outside bar own=77; tweezer bottom=19, tweezer top=27 (tol 0.05 x ATR14)
- gaps: open != prev close on 51.6% of bars; |gap| > 0.1 ATR on 0.00%; median |gap|/ATR = 0.0003
- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw=31, with prior down=23; Hanging Man raw=10, with prior up=4; same bar both=1

## SOLUSDT 1h (720 bars)
- CDLDOJI talib=118 own=118 disagree=0; CDLSPINNINGTOP talib=173 own=173 disagree=0; CDLHAMMER talib=16 own=16 disagree=0; CDLHANGINGMAN talib=9 own=9 disagree=0; CDLSHOOTINGSTAR talib=1 own=1 disagree=0; CDLINVERTEDHAMMER talib=1 own=1 disagree=0; CDLENGULFING talib=140 own=140 disagree=0; CDLPIERCING talib=0 own=0 disagree=0; CDL3BLACKCROWS talib=0 own=0 disagree=0; CDLMORNINGSTAR talib=5 own=5 disagree=0; CDLEVENINGSTAR talib=4 own=4 disagree=0; CDLDARKCLOUDCOVER talib=0 own=0 disagree=0; 3WS_SIMPLIFIED talib=0 own=0 disagree=0; RF3_SIMPLIFIED talib=0 own=1 disagree=1
- inside bar own=126 vs pandas-ta-classic cdl_inside=126 disagree=0
- outside bar own=68; tweezer bottom=30, tweezer top=36 (tol 0.05 x ATR14)
- gaps: open != prev close on 52.9% of bars; |gap| > 0.1 ATR on 0.00%; median |gap|/ATR = 0.0082
- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw=16, with prior down=7; Hanging Man raw=9, with prior up=1; same bar both=1

## BNBUSDT 1h (720 bars)
- CDLDOJI talib=108 own=108 disagree=0; CDLSPINNINGTOP talib=150 own=150 disagree=0; CDLHAMMER talib=22 own=22 disagree=0; CDLHANGINGMAN talib=11 own=11 disagree=0; CDLSHOOTINGSTAR talib=5 own=5 disagree=0; CDLINVERTEDHAMMER talib=1 own=1 disagree=0; CDLENGULFING talib=137 own=138 disagree=0; CDLPIERCING talib=0 own=0 disagree=0; CDL3BLACKCROWS talib=0 own=0 disagree=0; CDLMORNINGSTAR talib=2 own=2 disagree=0; CDLEVENINGSTAR talib=1 own=1 disagree=0; CDLDARKCLOUDCOVER talib=0 own=0 disagree=0; 3WS_SIMPLIFIED talib=0 own=0 disagree=0; RF3_SIMPLIFIED talib=0 own=1 disagree=1
- inside bar own=126 vs pandas-ta-classic cdl_inside=126 disagree=0
- outside bar own=72; tweezer bottom=22, tweezer top=27 (tol 0.05 x ATR14)
- gaps: open != prev close on 46.3% of bars; |gap| > 0.1 ATR on 0.00%; median |gap|/ATR = 0.0000
- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw=22, with prior down=13; Hanging Man raw=11, with prior up=4; same bar both=1

## XRPUSDT 1h (720 bars)
- CDLDOJI talib=106 own=106 disagree=0; CDLSPINNINGTOP talib=162 own=162 disagree=0; CDLHAMMER talib=14 own=14 disagree=0; CDLHANGINGMAN talib=5 own=5 disagree=0; CDLSHOOTINGSTAR talib=6 own=6 disagree=0; CDLINVERTEDHAMMER talib=4 own=4 disagree=0; CDLENGULFING talib=140 own=140 disagree=0; CDLPIERCING talib=0 own=0 disagree=0; CDL3BLACKCROWS talib=0 own=0 disagree=0; CDLMORNINGSTAR talib=4 own=4 disagree=0; CDLEVENINGSTAR talib=4 own=4 disagree=0; CDLDARKCLOUDCOVER talib=0 own=0 disagree=0; 3WS_SIMPLIFIED talib=0 own=0 disagree=0; RF3_SIMPLIFIED talib=0 own=0 disagree=0
- inside bar own=131 vs pandas-ta-classic cdl_inside=131 disagree=0
- outside bar own=49; tweezer bottom=22, tweezer top=31 (tol 0.05 x ATR14)
- gaps: open != prev close on 50.1% of bars; |gap| > 0.1 ATR on 0.00%; median |gap|/ATR = 0.0056
- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw=14, with prior down=8; Hanging Man raw=5, with prior up=5; same bar both=0

## BTCUSDT 15m (2880 bars)
- CDLDOJI talib=395 own=395 disagree=0; CDLSPINNINGTOP talib=560 own=560 disagree=0; CDLHAMMER talib=111 own=111 disagree=0; CDLHANGINGMAN talib=29 own=29 disagree=0; CDLSHOOTINGSTAR talib=16 own=16 disagree=0; CDLINVERTEDHAMMER talib=16 own=16 disagree=0; CDLENGULFING talib=556 own=556 disagree=0; CDLPIERCING talib=0 own=0 disagree=0; CDL3BLACKCROWS talib=0 own=0 disagree=0; CDLMORNINGSTAR talib=3 own=3 disagree=0; CDLEVENINGSTAR talib=9 own=9 disagree=0; CDLDARKCLOUDCOVER talib=0 own=0 disagree=0; 3WS_SIMPLIFIED talib=1 own=3 disagree=2; RF3_SIMPLIFIED talib=1 own=6 disagree=5
- inside bar own=509 vs pandas-ta-classic cdl_inside=509 disagree=0
- outside bar own=277; tweezer bottom=149, tweezer top=118 (tol 0.05 x ATR14)
- gaps: open != prev close on 48.2% of bars; |gap| > 0.1 ATR on 0.00%; median |gap|/ATR = 0.0000
- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw=111, with prior down=57; Hanging Man raw=29, with prior up=15; same bar both=1

## BTCUSDT 5m (8640 bars)
- CDLDOJI talib=1111 own=1111 disagree=0; CDLSPINNINGTOP talib=1377 own=1377 disagree=0; CDLHAMMER talib=310 own=310 disagree=0; CDLHANGINGMAN talib=153 own=153 disagree=0; CDLSHOOTINGSTAR talib=54 own=54 disagree=0; CDLINVERTEDHAMMER talib=42 own=42 disagree=0; CDLENGULFING talib=1599 own=1599 disagree=0; CDLPIERCING talib=3 own=3 disagree=0; CDL3BLACKCROWS talib=2 own=2 disagree=0; CDLMORNINGSTAR talib=20 own=20 disagree=0; CDLEVENINGSTAR talib=30 own=30 disagree=0; CDLDARKCLOUDCOVER talib=4 own=4 disagree=0; 3WS_SIMPLIFIED talib=13 own=32 disagree=27; RF3_SIMPLIFIED talib=3 own=9 disagree=12
- inside bar own=1277 vs pandas-ta-classic cdl_inside=1277 disagree=0
- outside bar own=710; tweezer bottom=477, tweezer top=411 (tol 0.05 x ATR14)
- gaps: open != prev close on 49.3% of bars; |gap| > 0.1 ATR on 0.00%; median |gap|/ATR = 0.0000
- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw=310, with prior down=145; Hanging Man raw=153, with prior up=63; same bar both=10

## BTCUSDT 1m (43200 bars)
- CDLDOJI talib=5918 own=5918 disagree=0; CDLSPINNINGTOP talib=3814 own=3814 disagree=0; CDLHAMMER talib=2052 own=2052 disagree=0; CDLHANGINGMAN talib=1216 own=1216 disagree=0; CDLSHOOTINGSTAR talib=350 own=350 disagree=0; CDLINVERTEDHAMMER talib=332 own=332 disagree=0; CDLENGULFING talib=7430 own=7430 disagree=0; CDLPIERCING talib=29 own=29 disagree=0; CDL3BLACKCROWS talib=28 own=28 disagree=0; CDLMORNINGSTAR talib=130 own=130 disagree=0; CDLEVENINGSTAR talib=154 own=154 disagree=0; CDLDARKCLOUDCOVER talib=30 own=30 disagree=0; 3WS_SIMPLIFIED talib=300 own=458 disagree=438; RF3_SIMPLIFIED talib=9 own=58 disagree=63
- inside bar own=5211 vs pandas-ta-classic cdl_inside=5211 disagree=0
- outside bar own=3205; tweezer bottom=3345, tweezer top=3029 (tol 0.05 x ATR14)
- gaps: open != prev close on 48.8% of bars; |gap| > 0.1 ATR on 0.00%; median |gap|/ATR = 0.0000
- trend filter (EMA20 slope over 5 closed bars, ATR units): Hammer raw=2052, with prior down=996; Hanging Man raw=1216, with prior up=631; same bar both=278
