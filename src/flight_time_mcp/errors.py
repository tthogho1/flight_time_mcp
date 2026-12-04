"""アプリケーションの例外（詳細設計 3-2）。"""


class AppError(Exception):
    """アプリケーション例外の基底クラス。"""

    error_code = "internal_error"


class InvalidArgumentError(AppError):
    """業務上の入力不正。ツールの結果で isError: true として返す。"""

    error_code = "invalid_argument"


class DataNotReadyError(AppError):
    """データの読み込みが終わっていない。"""

    error_code = "not_ready"


class DataLoadError(AppError):
    """起動時のデータ読み込みに失敗した。プロセスを終了させる。"""

    error_code = "data_load_failed"
