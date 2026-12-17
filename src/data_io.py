import os

import duckdb
import pandas as pd

# Bucket name on Cloudflare R2
BUCKET = "ds-data"


def get_connection() -> duckdb.DuckDBPyConnection:

    """
    Create a DuckDB connection authenticated to Cloudflare R2.

    Description:
        Loads the httpfs extension and registers an R2 secret built from
        the Codespaces secrets R2_ACCOUNT_ID, R2_KEY_ID and R2_SECRET.
        The secret exists only within this connection and is never
        written to disk.

    Args:
        None.

    Returns:
        duckdb.DuckDBPyConnection: Connection ready to read and write r2:// paths.
    """

    # Read credentials from environment variables
    account_id = os.environ["R2_ACCOUNT_ID"]
    key_id = os.environ["R2_KEY_ID"]
    secret = os.environ["R2_SECRET"]

    # Register R2 credentials in DuckDB
    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs;")
    con.execute(f"""
        CREATE OR REPLACE SECRET r2 (
            TYPE r2,
            KEY_ID '{key_id}',
            SECRET '{secret}',
            ACCOUNT_ID '{account_id}'
        );
    """)

    return con


def load_data(
    con: duckdb.DuckDBPyConnection,
    path: str,
    columns: str = "*",
    where: str | None = None,
    file_format: str = "parquet"
) -> pd.DataFrame:

    """
    Load a Parquet or CSV dataset from R2 into a pandas DataFrame.

    Description:
        Reads every file of the given format under the dataset folder, including
        Hive-style partition folders (e.g. snapshot_month=2024-01/).
        Column selection and row filters are pushed down to the Parquet
        scan, so only the required columns and partitions are downloaded.
        CSV files are always downloaded in full.

    Args:
        con (duckdb.DuckDBPyConnection)     : Connection from get_connection().
        path (str)                          : Dataset folder inside the bucket, e.g. "raw/loan_book".
        columns (str)                       : Comma-separated column list (Default: "*").
        where (str | None)                  : SQL filter condition (Default: None).
        file_format (str)                   : "parquet" or "csv" (Default: "parquet").

    Returns:
        pd.DataFrame: Selected columns and rows of the dataset.
    """

    # Select reader by file format
    readers = {"parquet": "read_parquet", "csv": "read_csv"}
    if file_format not in readers:
        raise ValueError(f"file_format must be one of {list(readers)}, got '{file_format}'")

    # Build query over all files in the dataset folder
    query = (
        f"SELECT {columns} "
        f"FROM {readers[file_format]}('r2://{BUCKET}/{path}/**/*.{file_format}', hive_partitioning = true)"
    )
    if where:
        query += f" WHERE {where}"
    
    # Drop pandas index column stored by to_parquet(), if present
    df = con.execute(query).df()
    
    return df.drop(columns = "__index_level_0__", errors = "ignore")


def save_data(
    con: duckdb.DuckDBPyConnection,
    df: pd.DataFrame,
    path: str,
    partition_by: list | None = None
) -> None:

    """
    Save a pandas DataFrame to R2 as Parquet, named after its folder.

    Description:
        The file name is taken from the last folder in path. Without
        partition_by, writes a single file to <path>/<folder>.parquet
        (e.g. "processed/pd_sample" --> processed/pd_sample/pd_sample.parquet).
        With partition_by, writes Hive-style partition folders under
        <path>/ with files named <folder>_0.parquet, <folder>_1.parquet,
        and so on. In both cases load_data() reads the dataset back from
        the same folder. Files with the same name are overwritten;
        existing partitions not present in df are left untouched.

    Args:
        con (duckdb.DuckDBPyConnection)     : Connection from get_connection().
        df (pd.DataFrame)                   : Data to save.
        path (str)                          : Dataset folder inside the bucket, e.g. "processed/pd_sample".
        partition_by (list | None)          : Columns to partition by (Default: None).

    Returns:
        None: Data is written to R2.
    """

    # Use folder name as file name
    folder = path.rstrip("/")
    file_name = folder.split("/")[-1]

    # Expose DataFrame to DuckDB
    con.register("tmp_df", df)

    # Write partitioned folders or a single file
    if partition_by:
        partition_cols = ", ".join(partition_by)
        con.execute(
            f"COPY tmp_df TO 'r2://{BUCKET}/{folder}' "
            f"(FORMAT parquet, PARTITION_BY ({partition_cols}), "
            f"FILENAME_PATTERN '{file_name}_{{i}}', OVERWRITE_OR_IGNORE)"
        )
    else:
        con.execute(f"COPY tmp_df TO 'r2://{BUCKET}/{folder}/{file_name}.parquet' (FORMAT parquet)")

    con.unregister("tmp_df")
