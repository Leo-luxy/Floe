
# em_financial_collector.py
"""
em_financial_collector.py
功能：从东方财富网抓取三类财务数据（杜邦分析、增长率、主要财务指标）
特点：
1. 支持增量更新，只抓取新数据
2. 按股票代码保存到对应文件夹
3. 自动合并新旧数据，避免重复
4. 支持命令行参数指定股票代码
"""

import os
import sys
import time
from datetime import datetime
from typing import Optional, Dict

import pandas as pd

# 添加项目根目录到Python路径
sys.path.append(os.path.dirname(os.path.abspath(__file__)))
from config import DATA_DIR


class EastmoneyFinancialCollector:
    """从东方财富网抓取股票财务数据"""

    def __init__(self, ticker: str):
        """
        初始化抓取器
        :param ticker: 股票代码，例如：300433.SZ
        """
        self.ticker = ticker
        self.code = ticker.split('.')[0]
        self.stock_dir = os.path.join(DATA_DIR, ticker)
        
        # 确保股票目录存在
        os.makedirs(self.stock_dir, exist_ok=True)

    def _load_existing_data(self, filename: str) -> Optional[pd.DataFrame]:
        """加载已存在的数据文件"""
        file_path = os.path.join(self.stock_dir, filename)
        if os.path.exists(file_path):
            try:
                df = pd.read_csv(file_path)
                print(f"  加载已有数据: {len(df)} 条记录")
                return df
            except Exception as e:
                print(f"  加载已有数据时出错: {e}")
                return None
        return None

    def _save_data(self, df: pd.DataFrame, filename: str) -> bool:
        """保存数据到CSV文件"""
        file_path = os.path.join(self.stock_dir, filename)
        try:
            df.to_csv(file_path, index=False, encoding='utf-8-sig')
            print(f"  数据已保存: {file_path} ({len(df)} 条记录)")
            return True
        except Exception as e:
            print(f"  保存数据时出错: {e}")
            return False

    def _merge_data(self, new_df: pd.DataFrame, existing_df: Optional[pd.DataFrame], 
                    date_column: str = 'REPORT_DATE') -> pd.DataFrame:
        """合并新旧数据，避免重复"""
        if existing_df is None or existing_df.empty:
            return new_df
        
        if new_df is None or new_df.empty:
            return existing_df
        
        # 确保日期列格式一致
        if date_column in new_df.columns:
            new_df[date_column] = pd.to_datetime(new_df[date_column])
        if date_column in existing_df.columns:
            existing_df[date_column] = pd.to_datetime(existing_df[date_column])
        
        # 合并数据
        combined = pd.concat([existing_df, new_df], ignore_index=True)
        
        # 根据日期列和可能的类型列去重，保留最新数据
        if date_column in combined.columns:
            # 对于增长率数据，需要同时考虑 REPORT_DATE 和 INTERFACE_TYPE
            if 'INTERFACE_TYPE' in combined.columns:
                combined = combined.drop_duplicates(subset=[date_column, 'INTERFACE_TYPE'], keep='last')
            else:
                combined = combined.drop_duplicates(subset=[date_column], keep='last')
            combined = combined.sort_values(by=date_column, ascending=True)
        
        return combined
    
    def _get_quarter_difference(self, date1: datetime, date2: datetime) -> int:
        """计算两个日期之间的季度差"""
        # 计算两个日期的季度数
        quarter1 = (date1.month - 1) // 3 + 1
        quarter2 = (date2.month - 1) // 3 + 1
        
        # 计算总季度差
        total_quarters = (date2.year - date1.year) * 4 + (quarter2 - quarter1)
        return max(0, total_quarters)
    
    def _get_latest_report_date(self, filename: str) -> Optional[datetime]:
        """获取本地数据文件中的最新报告日期"""
        existing_df = self._load_existing_data(filename)
        if existing_df is not None and not existing_df.empty:
            if 'REPORT_DATE' in existing_df.columns:
                # 转换为日期类型
                existing_df['REPORT_DATE'] = pd.to_datetime(existing_df['REPORT_DATE'])
                # 获取最新日期
                latest_date = existing_df['REPORT_DATE'].max()
                return latest_date
        return None

    def _fetch_financial_kind(self, kind: str, filename: str, label: str) -> Optional[pd.DataFrame]:
        """按类型增量抓取东方财富 F10 财务表。"""
        print(f"\n[{self.ticker}] 抓取{label}...")
        latest_report_date = self._get_latest_report_date(filename)
        if latest_report_date:
            quarter_diff = self._get_quarter_difference(latest_report_date, datetime.now())
            if quarter_diff < 1:
                print(f"  数据为最新，最新报告日期: {latest_report_date.strftime('%Y-%m-%d')}")
                return self._load_existing_data(filename)

        import data_hub
        fetched = data_hub.fetch("stock_em_financial", ticker=self.ticker, kind=kind)
        if fetched is None or fetched.empty:
            print(f"  未获取到{label}")
            return None

        df = fetched.copy()
        for col in ('REPORT_DATE', 'NOTICE_DATE', 'UPDATE_DATE'):
            if col in df.columns:
                df[col] = pd.to_datetime(df[col])

        existing_df = self._load_existing_data(filename)
        merged_df = self._merge_data(df, existing_df, 'REPORT_DATE')
        self._save_data(merged_df, filename)
        return merged_df

    def fetch_dupont_data(self) -> Optional[pd.DataFrame]:
        """抓取杜邦分析数据"""
        return self._fetch_financial_kind("dupont", f"{self.ticker}_dupont_data.csv", "杜邦分析数据")

    def fetch_growth_ratio_data(self) -> Optional[pd.DataFrame]:
        """抓取增长率数据"""
        return self._fetch_financial_kind("growth", f"{self.ticker}_growth_ratio_data.csv", "增长率数据")

    def fetch_main_financial_data(self) -> Optional[pd.DataFrame]:
        """抓取主要财务指标数据"""
        return self._fetch_financial_kind("main", f"{self.ticker}_main_financial_data.csv", "主要财务指标数据")

    def fetch_all_data(self) -> Dict[str, Optional[pd.DataFrame]]:
        """抓取所有三类财务数据"""
        print(f"\n{'='*60}")
        print(f"开始从东方财富网抓取 {self.ticker} 的股票财务数据")
        print(f"{'='*60}")
        
        results = {}
        
        # 1. 抓取杜邦分析数据
        try:
            results['dupont'] = self.fetch_dupont_data()
        except Exception as e:
            print(f"抓取杜邦分析数据时出错: {e}")
            results['dupont'] = None
        
        # 2. 抓取增长率数据
        try:
            results['growth_ratio'] = self.fetch_growth_ratio_data()
        except Exception as e:
            print(f"抓取增长率数据时出错: {e}")
            results['growth_ratio'] = None
        
        # 3. 抓取主要财务指标数据
        try:
            results['main_financial'] = self.fetch_main_financial_data()
        except Exception as e:
            print(f"抓取主要财务指标数据时出错: {e}")
            results['main_financial'] = None
        
        # 打印汇总信息
        print(f"\n{'='*60}")
        print(f"{self.ticker} 数据抓取完成汇总：")
        print(f"{'='*60}")
        for data_type, df in results.items():
            if df is not None and not df.empty:
                print(f"  {data_type}: {len(df)} 条记录")
            else:
                print(f"  {data_type}: 抓取失败")
        print(f"{'='*60}")
        
        return results


def main():
    """主函数"""
    import argparse
    
    parser = argparse.ArgumentParser(description='从东方财富网抓取股票财务数据')
    parser.add_argument('--ticker', type=str, required=True, 
                       help='股票代码，例如：300433.SZ')
    parser.add_argument('--type', type=str, choices=['dupont', 'growth', 'main', 'all'],
                       default='all', help='抓取数据类型（默认all）')
    args = parser.parse_args()
    
    collector = EastmoneyFinancialCollector(args.ticker)
    
    if args.type == 'dupont':
        collector.fetch_dupont_data()
    elif args.type == 'growth':
        collector.fetch_growth_ratio_data()
    elif args.type == 'main':
        collector.fetch_main_financial_data()
    else:
        collector.fetch_all_data()
    
    print("\n数据抓取完成！")


if __name__ == "__main__":
    main()
