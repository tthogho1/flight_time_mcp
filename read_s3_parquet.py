"""
S3上のParquet形式データをDuckDBで読み込むサンプルスクリプト。

対象パス:
  s3://wikivoyage-bucket/pages/oag-export/data

拡張子が付いていないファイル(例: part-00000, data_0001 など)でも
Parquet形式であれば read_parquet() で読み込み可能です。
"""

import duckdb

# OAGスケジュールデータの正式なカラム名(Parquetファイル自体にはカラム名が
# 保存されていないため、既知のスキーマ定義から明示的に割り当てる)
OAG_COLUMNS = [
    "CARRIER", "CARRIER_CD_ICAO", "FLTNO", "FLTSUFFX", "DEPAPT",
    "DEP_PORT_CD_ICAO", "DEPTERM", "DEPCITY", "DEPCTRY", "ARRAPT",
    "ARR_PORT_CD_ICAO", "ARRTERM", "ARRCITY", "ARRCTRY", "DEPTIM",
    "ARRTIM", "ARRDAY", "ELPTIM", "FLIGHT_DATE", "STOPS",
    "GENACFT", "INPACFT", "EQUIPMENT_CD_ICAO", "ACFTCHANGE", "SERVICE",
    "PX", "MEALS", "FRTCLASS", "TONS", "COMM10_50",
    "OPERATING", "GHOST", "DUPCARFL", "SAD", "SAD_NAME",
    "ACFT_OWNER", "RESTRICT", "DOMINT", "ROUTING", "LONGEST",
    "INTAPT", "DISTANCE", "GOVT_APP", "INFLTSERVICE", "SECUREFLT",
    "FIRST_CLASS_SEATS", "BUSINESS_CLASS_SEATS", "PREMIUM_ECONOMY_CLASS_SEATS",
    "ECONOMY_PLUS_CLASS_SEATS", "ECONOMY_CLASS_SEATS", "TOTAL_SEATS",
    "OAG_SCHEDULE_FINGERPRINT", "FILE_DATE",
]


def main():
    con = duckdb.connect()

    # S3アクセスに必要な httpfs 拡張をインストール・ロード
    con.execute("INSTALL httpfs;")
    con.execute("LOAD httpfs;")

    # IAMロールを使用する場合: CREDENTIAL_CHAIN プロバイダーが
    # EC2インスタンスロール / ECSタスクロール / AssumeRole 等を自動検出します。
    # (ローカル実行時は ~/.aws/credentials や AWS_PROFILE 環境変数も利用されます)
    con.execute(
        """
        CREATE OR REPLACE SECRET s3_secret (
            TYPE S3,
            PROVIDER CREDENTIAL_CHAIN,
            REGION 'ap-northeast-1'
        );
        """
    )

    base_path = "s3://wikivoyage-bucket/pages/oag-export/data"

    # "data" 自体が単一のParquetファイル
    query = f"SELECT * FROM read_parquet('{base_path}')"

    print(f"Running: {query}")
    df = con.execute(query).df()

    # Parquet自体にはカラム名が無いため、既知のOAGスキーマ名を割り当てる
    if len(df.columns) == len(OAG_COLUMNS):
        df.columns = OAG_COLUMNS
    else:
        print(
            f"警告: カラム数が一致しません "
            f"(データ: {len(df.columns)}列, 定義: {len(OAG_COLUMNS)}列)。"
            " カラム名の割り当てをスキップします。"
        )

    print(f"Rows: {len(df)}")
    print(df.head())

    return df


if __name__ == "__main__":
    main()

