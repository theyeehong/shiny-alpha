from datetime import date
import math
import unittest
from shiny_alpha.reporting.price_returns import calculate_overnight_prices,calendar_from_rows


class PriceReturnTests(unittest.TestCase):
    def test_compounding_is_not_sum_and_exit_date_owns_month(self):
        days=[date(2020,12,31),date(2021,1,4),date(2021,1,5)]
        plans={days[0]:{'SOXL':1},days[1]:{'SOXL':1}}
        prices={('SOXL',days[0]):(1,100),('SOXL',days[1]):(110,100),('SOXL',days[2]):(90,100)}
        result=calculate_overnight_prices(days,plans,prices)
        self.assertAlmostEqual(result.monthly[2021,1],-.01)
        self.assertNotIn((2020,12),result.monthly)
        self.assertAlmostEqual(result.annual[2021],-.01)

    def test_price_basis_is_split_adjusted_and_capital_is_not_an_input(self):
        first,last=date(2020,1,3),date(2020,1,6)
        result=calculate_overnight_prices([first,last],{first:{'SOXL':.2}},
            {('SOXL',first):(40,50),('SOXL',last):(50,60)})
        self.assertEqual(result.rows[0]['return'],0)

    def test_basket_uses_relative_target_weights_not_share_quantities(self):
        first,last=date(2020,1,3),date(2020,1,6)
        prices={('A',first):(100,100),('A',last):(110,100),('B',first):(100,100),('B',last):(90,100)}
        result=calculate_overnight_prices([first,last],{first:{'A':.3,'B':.1}},prices)
        self.assertAlmostEqual(result.rows[0]['return'],.05)

    def test_missing_prices_weights_and_invalid_quotes_are_not_flat_filled(self):
        first,last=date(2020,1,3),date(2020,1,6)
        with self.assertRaises(ValueError):
            calculate_overnight_prices([first,last],{}, {})
        with self.assertRaises(ValueError):
            calculate_overnight_prices([first,last],{first:{'A':1}}, {})
        with self.assertRaises(ValueError):
            calculate_overnight_prices([first,last],{first:{'A':1}}, {('A',first):(1,0),('A',last):(1,1)})
        with self.assertRaises(ValueError):
            calculate_overnight_prices([first,last],{first:{'A':math.nan}}, {})

    def test_explicit_empty_signal_is_zero_but_unpaired_final_entry_is_rejected(self):
        first,last=date(2020,1,3),date(2020,1,6)
        self.assertEqual(calculate_overnight_prices([first,last],{first:{}},{}).rows[0]['return'],0)
        with self.assertRaises(ValueError):
            calculate_overnight_prices([first,last],{first:{},last:{}},{})


if __name__=='__main__':unittest.main()
