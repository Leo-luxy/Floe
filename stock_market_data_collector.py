
# stock_market_data_collector.py
# 功能：专门获取股票的估值、资金流和融资融券数据
# 实现原理：
# 1. 从命令行参数或config.py中获取股票列表
# 2. 对每只股票，使用akshare获取估值、资金流和融资融券数据
# 3. 增量更新：如果本地已有数据，只获取新数据并追加
# 4. 进行错误处理，防止数据获取失败
# 5. 将数据保存为csv格式

import akshare as ak
import pandas as pd
import os
import time
import random
import sys
import argparse
from datetime import datetime, timedelta

# 导入配置
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
try:
    from net_guard import apply_collector_socket_timeout, ensure_network_ready
    ensure_network_ready()
except Exception:
    apply_collector_socket_timeout = None

from config import DATA_DIR, STOCK_TICKERS


def _market_prefix(ticker: str) -> str:
    upper = str(ticker or '').strip().upper()
    if upper.endswith('.SH'):
        return 'sh'
    if upper.endswith('.BJ'):
        return 'bj'
    return 'sz'


def _atomic_write_df_csv(df: pd.DataFrame, output_file: str) -> None:
    parent = os.path.dirname(os.path.abspath(output_file))
    os.makedirs(parent, exist_ok=True)
    tmp_path = os.path.join(parent, f".{os.path.basename(output_file)}.{os.getpid()}.tmp")
    try:
        df.to_csv(tmp_path, index=False, encoding='utf-8-sig')
        os.replace(tmp_path, output_file)
    finally:
        if os.path.exists(tmp_path):
            try:
                os.remove(tmp_path)
            except OSError:
                pass


def _save_incremental_df(df: pd.DataFrame, output_file: str, label: str):
    """按日期增量写入 CSV；若存在本地文件则严格对齐列顺序，列集合不兼容时原子合并覆写。"""
    existing_df = None
    last_date = None
    if os.path.exists(output_file):
        try:
            existing_df = pd.read_csv(output_file)
            if not existing_df.empty:
                ex_date_cols = [col for col in existing_df.columns if 'date' in col.lower() or '日期' in col]
                if ex_date_cols:
                    ex_date_col = ex_date_cols[0]
                    try:
                        parsed_ex = pd.to_datetime(existing_df[ex_date_col])
                        last_date = parsed_ex.max()
                        print(f"本地已有{label}数据，最后日期: {last_date.strftime('%Y-%m-%d')}")
                    except Exception as e:
                        print(f"解析日期时出错: {str(e)}")
                        last_date = None
        except Exception as e:
            print(f"读取本地{label}数据时出错: {str(e)}")
            existing_df = None

    date_columns = [col for col in df.columns if 'date' in col.lower() or '日期' in col]
    if date_columns:
        date_col = date_columns[0]
        try:
            df = df.copy()
            df[date_col] = pd.to_datetime(df[date_col])
            if last_date is not None:
                new_data = df[df[date_col] > last_date].copy()
                if not new_data.empty:
                    existing_cols = list(existing_df.columns) if existing_df is not None else []
                    if existing_cols and set(existing_cols).issubset(new_data.columns):
                        new_data = new_data.reindex(columns=existing_cols)
                        new_data.to_csv(output_file, mode='a', header=False, index=False, encoding='utf-8-sig')
                    elif existing_df is not None and not existing_df.empty:
                        merged = pd.concat([existing_df, new_data], ignore_index=True)
                        _atomic_write_df_csv(merged, output_file)
                    else:
                        _atomic_write_df_csv(new_data, output_file)
                    print(f"{label}数据已追加到: {output_file}")
                    print(f"共追加 {len(new_data)} 条数据")
                else:
                    print(f"{label}数据已是最新，无需更新")
                return df
            _atomic_write_df_csv(df, output_file)
            print(f"{label}数据已保存到: {output_file}")
            print(f"共获取 {len(df)} 条数据")
            return df
        except Exception as e:
            print(f"处理{label}数据日期时出错: {str(e)}")
            _atomic_write_df_csv(df, output_file)
            print(f"{label}数据已保存到: {output_file}")
            print(f"共获取 {len(df)} 条数据")
            return df

    _atomic_write_df_csv(df, output_file)
    print(f"{label}数据已保存到: {output_file}")
    print(f"共获取 {len(df)} 条数据")
    return df


def _fetch_and_save_market_series(ticker: str, capability: str, suffix: str, label: str):
    """统一通过 data_hub 拉取并增量保存个股估值或资金流数据。"""
    print(f"\n开始获取 {ticker} 的{label}数据...")
    _market_prefix(ticker)
    stock_dir = os.path.join(DATA_DIR, ticker)
    os.makedirs(stock_dir, exist_ok=True)
    output_file = os.path.join(stock_dir, f"{ticker}_{suffix}.csv")

    try:
        import data_hub
        try:
            df = data_hub.fetch(capability, ticker=ticker)
        except Exception as e1:
            print(f"使用 data_hub 获取{label}指标失败（主备通道均不可用）: {str(e1)}")
            return None
        if df is not None and not df.empty:
            return _save_incremental_df(df, output_file, label)
        print(f"未获取到 {ticker} 的{label}数据")
        return None
    except Exception as e:
        print(f"获取{label}数据时出错: {str(e)}")
        return None


def get_stock_valuation_data(ticker):
    """获取单个股票的估值数据"""
    return _fetch_and_save_market_series(ticker, "stock_valuation", "valuation", "估值")


def get_stock_fund_flow_data(ticker):
    """获取单个股票的资金流数据"""
    return _fetch_and_save_market_series(ticker, "stock_fund_flow", "fund_flow", "资金流")


def main():
    """主函数"""
    # 解析命令行参数
    try:
        from net_guard import apply_collector_socket_timeout
        # akshare 资金流/估值接口未设超时，对端不响应时会无限挂起
        apply_collector_socket_timeout(25)
    except Exception:
        pass
    parser = argparse.ArgumentParser(description='收集股票估值和资金流数据')
    parser.add_argument('--ticker', type=str, help='指定股票代码，例如：300433.SZ')
    args = parser.parse_args()
    
    print("开始收集估值和资金流数据...")
    
    # 确定股票列表
    if args.ticker:
        # 使用指定的股票
        stock_tickers = {args.ticker: args.ticker}
        print(f"处理指定股票: {args.ticker}")
    else:
        # 使用配置文件中的股票列表
        # 或者使用自定义的股票列表
        stock_tickers = STOCK_TICKERS
        print("处理配置文件中的股票列表")
    
    # 遍历所有股票
    for name, ticker in stock_tickers.items():
        print(f"\n=== 处理股票: {name} ({ticker}) ===")
        get_stock_valuation_data(ticker)
        get_stock_fund_flow_data(ticker)
    
    print("\n估值和资金流数据收集完成！")


if __name__ == "__main__":
    main()
