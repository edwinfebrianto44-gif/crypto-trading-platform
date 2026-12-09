# TA-Lib C source: trend context & candle settings

Kutipan baris komentar pendek dari source TA-Lib (BSD), diambil otomatis.

- [`ta_CDLHAMMER.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLHAMMER.c): syarat = small real body; long lower shadow; no, or very short, upper shadow; body below or near the lows of the previous candle | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLHANGINGMAN.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLHANGINGMAN.c): syarat = small real body; long lower shadow; no, or very short, upper shadow; body above or near the highs of the previous candle | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLINVERTEDHAMMER.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLINVERTEDHAMMER.c): syarat = small real body; long upper shadow; no, or very short, lower shadow; gap down | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLSHOOTINGSTAR.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLSHOOTINGSTAR.c): syarat = small real body; long upper shadow; no, or very short, lower shadow; gap up from prior real body | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLENGULFING.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLENGULFING.c): syarat = first: black (white) real body; second: white (black) real body that engulfs the prior real body | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLPIERCING.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLPIERCING.c): syarat = first candle: long black candle; second candle: long white candle with open below previous day low and close at least at 50% of previous day | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLDARKCLOUDCOVER.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLDARKCLOUDCOVER.c): syarat = first candle: long white candle; second candle: black candle that opens above previous day high and closes within previous day real body; | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLMORNINGSTAR.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLMORNINGSTAR.c): syarat = first candle: long black real body; second candle: star (Short real body gapping down); third candle: white real body that moves well within the first candle's real body | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLEVENINGSTAR.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLEVENINGSTAR.c): syarat = first candle: long white real body; second candle: star (short real body gapping up); third candle: black real body that moves well within the first candle's real body | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDL3WHITESOLDIERS.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDL3WHITESOLDIERS.c): syarat = three white candlesticks with consecutively higher closes; Greg Morris wants them to be long, Steve Nison doesn't; anyway they should not be short; each candle opens within or near the previous white real body; each candle must have no or very short upper shadow; to differentiate this pattern from advance block, each candle must not be far shorter than the prior candle | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDL3BLACKCROWS.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDL3BLACKCROWS.c): syarat = three consecutive and declining black candlesticks; each candle must have no or very short lower shadow; each candle after the first must open within the prior candle's real body; the first candle's close should be under the prior white candle's high | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLDOJI.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLDOJI.c): syarat = open quite equal to close | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLSPINNINGTOP.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLSPINNINGTOP.c): syarat = small real body; shadows longer than the real body | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLRISEFALL3METHODS.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLRISEFALL3METHODS.c): syarat = first candle: long white (black) candlestick; then: group of falling (rising) small real body candlesticks (commonly black (white)) that hold within | candle settings = - | baris yang menyebut 'trend': 0
- [`ta_CDLHARAMI.c`](https://github.com/TA-Lib/ta-lib/blob/HEAD/src/ta_func/ta_CDLHARAMI.c): syarat = first candle: long white (black) real body; second candle: short real body totally engulfed by the first | candle settings = - | baris yang menyebut 'trend': 0

Default candle settings (`src/ta_common/ta_global.c`):

    { TA_BodyLong, TA_RangeType_RealBody, 10, 1.0 }, \
    { TA_BodyVeryLong, TA_RangeType_RealBody, 10, 3.0 }, \
    { TA_BodyShort, TA_RangeType_RealBody, 10, 1.0 }, \
    { TA_BodyDoji, TA_RangeType_HighLow, 10, 0.1 }, \
    { TA_ShadowLong, TA_RangeType_RealBody, 0, 1.0 }, \
    { TA_ShadowVeryLong, TA_RangeType_RealBody, 0, 2.0 }, \
    { TA_ShadowShort, TA_RangeType_Shadows, 10, 1.0 }, \
    { TA_ShadowVeryShort, TA_RangeType_HighLow, 10, 0.1 }, \
    { TA_Near, TA_RangeType_HighLow, 5, 0.2 }, \
    { TA_Far, TA_RangeType_HighLow, 5, 0.6 }, \
    { TA_Equal, TA_RangeType_HighLow, 5, 0.05 }
