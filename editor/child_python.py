# editor/child_python.py
# EDDy が別プロセスの Python を起こしてよいか(settings.json の editor.allow_child_python)。
#
# Python マクロ・正規表現の検索と置換・見出しの式の試験は、固まっても止められるように
# `python -c "<コード>"` の形で別プロセスを起こす。この形が会社の PC の監視に引っかかることが
# あるので、False にすると、これらの機能を使えなくする(別の起こし方に替えて動かすことはしない)。
MESSAGE = ("この PC では使えない設定です"
           "（settings.json の editor.allow_child_python が false）")

allowed = True


def configure(editor_settings) -> None:
    """設定の editor 節から読む。無ければ使える。"""
    global allowed
    value = (editor_settings or {}).get("allow_child_python", True)
    allowed = value is not False
