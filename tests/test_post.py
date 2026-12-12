"""post.py 後處理測試：tag 清理、s2hk 港繁、粵普規則、junk 過濾。"""
from pcinput.post import (
    clean_zh,
    finalize,
    is_junk,
    to_hant,
    yue2sch,
)


def test_clean_zh_strips_sensevoice_tags():
    assert clean_zh("<|zh|><|Hant|>佢唔喺度<|yue|><|NEUTRAL|>") == "佢唔喺度"
    assert clean_zh("<|zh|> 有 tag <|EN|> 混埋 ") == "有 tag 混埋"


def test_to_hant_uses_s2hk_not_s2t():
    # s2hk 出「裏面」；s2t 會出「裡面」—呢個斷言證明我哋用港式
    assert to_hant("发达") == "發達"
    assert to_hant("里面") == "裏面"


def test_yue2sch_longest_match_rules():
    assert yue2sch("唔該你幫我") == "請你幫我"           # 唔該→請（兩字規則優先過 唔→不）
    assert yue2sch("佢嘅嘢冇問題") == "他的東西沒有問題"  # 佢→他 嘅→的 嘢→東西 冇→沒有
    assert yue2sch("我哋唔得") == "我們不行"             # 我哋→我們 唔得→不行（兩字規則過 唔→不）


def test_is_junk_rejects_empty_single_repeat_punct():
    assert is_junk("") is True
    assert is_junk("好") is True                      # 單字
    assert is_junk("啊啊啊啊") is True                # 同一字重複
    assert is_junk("，。！") is True                  # 得標點
    assert is_junk("得個字") is False
    assert is_junk("check 下") is False


def test_finalize_composes_pipeline():
    raw = "<|zh|>唔該幫我檢查個檔"
    assert finalize(raw, written_mode=False) == "唔該幫我檢查個檔"
    assert finalize(raw, written_mode=True) == "請幫我檢查個檔"
    # written_mode=False：淨係清理＋轉繁，字句保留
    assert finalize("<|zh|>檢查完成", False) == "檢查完成"


def test_strip_punctuation_toggle():
    from pcinput.post import strip_punctuation

    assert strip_punctuation("你好，世界！hello, world. 123 😀") == "你好世界hello world 123 😀"
    assert strip_punctuation("佢話：「得㗎啦，無問題。」") == "佢話得㗎啦無問題"
    assert strip_punctuation("A-B_C（x）") == "ABCx"
    # finalize 第三參：預設保留標點；True 先刪
    assert finalize("<|zh|>你好，世界。", False) == "你好，世界。"
    assert finalize("<|zh|>你好，世界。", False, True) == "你好世界"


def test_finalize_output_script_toggle():
    """用戶要求：設定加「繁體／簡體輸出」。hant=s2hk 港繁；hans=唔轉（原生簡體）。"""
    raw = "<|zh|>帮我检查，发现发明"
    assert finalize(raw, False) == "幫我檢查，發現發明"   # 現行默認港繁
    assert finalize(raw, False, script="hans") == "帮我检查，发现发明"
    # hans 照樣過書面語規則＋去標點
    assert finalize("<|zh|>帮我检查，唔該。", True, True, "hans") != raw
