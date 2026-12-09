import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from guide_rating import grade_for, guide_rating, round_cost


def sample(repeat=1):
    pair = dict(repeat=repeat)
    for group, seconds, inputs in [('A', 10, 100), ('B', 6, 60)]:
        pair[group] = dict(first=dict(checks=[True, True]), hits=['已核实'],
                           final=dict(checks=[True, True], passed=True, seconds=seconds, interventions=0,
                                      usage=dict(input=inputs, uncached=1, output=1)))
    return pair


def fixture():
    tasks, runs = [], {}
    for i, focus in enumerate(['', '', '', 'find', 'apply', 'gap', 'boundary'], start=1):
        task = dict(id=f'F0{i}', dimensions=[focus] if focus else [], points=['知识'],
                    criterion_sources=[{'type': 'guide'}, {'type': 'extension'}] if i == 2
                    else [{'type': 'business'}, {'type': 'guide'}])
        if i in (5, 7):
            task['boundary'] = {'case': 'applies' if i == 5 else 'exempt'}
        runs[task['id']] = [sample()]
        if i in (2, 5):
            task['repeats'] = 2
            runs[task['id']].append(sample(2))
        tasks.append(task)
    dimensions = {
        'find': dict(rows=[dict(task_id='F04', repeat=1, read_line=1)]),
        'apply': dict(rows=[dict(task_id='F05', repeat=r, read_line=1, B=True) for r in (1, 2)]),
        'gap': dict(rows=[dict(task_id='F06', repeat=1, classification='covered')]),
        'boundary': dict(rows=[dict(task_ids=['F05', 'F07'], repeat=1, checks={'B': [True, True]})]),
        'stability': dict(rows=[dict(task=name, counts={'B': 2}, comparable=2) for name in ('F02', 'F05')]),
    }
    return dict(tasks=tasks), runs, dimensions


class GuideRatingV2Test(unittest.TestCase):
    def test_decimal_score_and_separate_bonus(self):
        plan, runs, dimensions = fixture()
        rating = guide_rating(dimensions, runs, 3, plan=plan, version=3)
        self.assertEqual(rating['score'], 43.33)
        self.assertEqual(rating['bonus']['points'], 3.33)
        self.assertTrue(all(v['max_points'] == 10 for v in rating['dimensions'].values()))

    def test_bands_and_stage_scores(self):
        for score, grade in [(20, 'D'), (21, 'C'), (59, 'C'), (60, 'B'), (79, 'B'), (80, 'A'),
                             (94, 'A'), (95, 'S'), (100, 'S')]:
            self.assertEqual(grade_for(score), grade)
        plan, runs, dimensions = fixture()
        for through, score, count in [(3, 44, 4), (6, 78, 7), (9, 100, 9)]:
            rating = guide_rating(dimensions, runs, through, plan=plan, version=2)
            self.assertEqual((rating['score'], rating['stage_cap'], len(rating['dimensions'])),
                             (score, score, count))
            self.assertEqual(rating['s_eligible'], through == 9)
            self.assertEqual(len(rating['rounds']), through)
        self.assertEqual([(r['task'], r['repeat']) for r in rating['rounds'][-2:]], [('F02', 2), ('F05', 2)])

    def test_s_requires_each_pair_even_if_total_resources_are_below_sixty_percent(self):
        plan, runs, dimensions = fixture()
        runs['F01'][0]['B']['final'].update(seconds=3, usage={'input': 25, 'output': 999999, 'uncached': 1})
        for change in [dict(seconds=6.00001), dict(usage={'input': 61, 'uncached': 1, 'output': 0}),
                       dict(interventions=1), dict(usage={'input': None, 'uncached': 1, 'output': 0})]:
            with self.subTest(change=change):
                runs['F05'][1]['B']['final'] = sample(2)['B']['final']
                runs['F05'][1]['B']['final'].update(change)
                rating = guide_rating(dimensions, runs, 9, plan=plan, version=2)
                self.assertGreaterEqual(rating['raw_score'], 95)
                self.assertEqual((rating['score'], rating['grade'], rating['s_eligible']), (94, 'A', False))
                self.assertEqual(sum(r['s_eligible'] for r in rating['rounds']), 8)

    def test_costs_use_cumulative_input_and_time_and_only_comparable_success(self):
        pair = sample()
        for b_input, expected in [(0, 1), (60, 1), (80, .75), (100, .5), (120, .25), (140, 0), (150, 0)]:
            pair['B']['final']['usage'].update(input=b_input, output=90000)
            row, credits = round_cost('F01', pair)
            self.assertEqual(credits['input'], expected)
            self.assertEqual(row['s_eligible'], b_input <= 60)
        pair['A']['final']['usage']['input'] = 0
        row, credits = round_cost('F01', pair)
        self.assertIsNone(row['input_ratio'])
        self.assertFalse(row['s_eligible'])
        self.assertEqual(credits['input'], 0)
        pair['A']['final'].update(passed=False, interventions=1)
        self.assertEqual(round_cost('F01', pair)[1], dict(feedback=1, input=0, time=0))
        pair['A']['final']['passed'] = True
        for interventions, expected in [(0, 1), (1, .5), (2, 0)]:
            pair['B']['final']['interventions'] = interventions
            self.assertEqual(round_cost('F01', pair)[1]['feedback'], expected)
        pair['B']['final']['passed'] = False
        self.assertEqual(round_cost('F01', pair)[1], dict(feedback=0, input=0, time=0))

    def test_only_applicable_rounds_affect_transfer_and_missing_acceptance_earns_no_cost(self):
        plan, runs, dimensions = fixture()
        runs['F01'][0]['B']['final']['seconds'] = 20
        runs['F02'][0]['B']['first']['checks'] = [True, False]
        rating = guide_rating(dimensions, runs, 3, plan=plan, version=2)
        self.assertEqual(rating['dimensions']['transfer']['points'], 0)
        self.assertEqual(rating['dimensions']['knowledge']['components']['business'], 8.89)
        runs['F02'][0]['B']['first']['checks'][1] = None
        missing = guide_rating(dimensions, runs, 3, plan=plan, version=2)['dimensions']['transfer']
        self.assertIsNone(missing['points'])
        self.assertTrue(all(v is None for v in missing['components'].values()))
        runs['F02'][0]['B']['first']['checks'][1] = True
        measured = guide_rating(dimensions, runs, 3, plan=plan, version=2)['dimensions']['transfer']
        self.assertEqual(measured['points'], 11.11)

    def test_costs_weight_tasks_equally_and_excluded_pair_limits_total_score(self):
        plan, runs, dimensions = fixture()
        runs['F02'][1]['B']['final']['seconds'] = 14
        rating = guide_rating(dimensions, runs, 9, plan=plan, version=2)
        self.assertEqual(rating['dimensions']['first_delivery']['components']['time'], .69)
        self.assertEqual(rating['dimensions']['transfer']['components']['time'], .37)
        del runs['F02'][1]
        sparse = guide_rating(dimensions, runs, 9, plan=plan, version=2)
        self.assertEqual((sparse['valid_pairs'], sparse['evidence_cap'], sparse['s_eligible']), (8, 93, False))
        empty = guide_rating(dimensions, {}, 3, plan=plan, version=2)
        self.assertIsNone(empty['score'])
        self.assertIsNone(empty['grade'])
        self.assertEqual(empty['evidence_cap'], 0)

    def test_v4_scores_final_acceptance_and_credits_cost_without_qualifying_for_s(self):
        plan, runs, _ = fixture()
        first, second = (runs[task_id][0]['B'] for task_id in ('F01', 'F02'))
        first['first']['checks'] = [False, True]
        first['final'].update(interventions=1, seconds=10, usage={'input': 100})
        second['final'].update(checks=[True, None], passed=False)
        del runs['F03']

        rating = guide_rating({}, runs, 3, plan=plan, version=4)

        self.assertEqual((rating['score'], rating['evidence_cap'], rating['grade']), (15.37, 22.22, 'D'))
        self.assertEqual((rating['business']['points'], rating['bonus']['points']), (15, .37))
        self.assertEqual([r['points'] for r in rating['rounds']], [10.37, 5])
        self.assertEqual(rating['rounds'][0]['bonus_parts'], dict(feedback=0, input=.19, time=.19))
        self.assertEqual(rating['rounds'][1]['bonus_points'], 0)

    def test_v4_full_credit_and_s_rating_require_nine_eligible_rounds(self):
        plan, runs, _ = fixture()
        rating = guide_rating({}, runs, 9, plan=plan, version=4)
        self.assertEqual((rating['score'], rating['grade']), (100, 'S'))
        self.assertEqual((rating['business']['points'], rating['bonus']['points']), (90, 10))
        runs['F04'][0]['B']['final']['usage']['input'] = 61
        rating = guide_rating({}, runs, 9, plan=plan, version=4)
        self.assertEqual((rating['score'], rating['grade'], rating['s_eligible']), (94.99, 'A', False))
        self.assertGreater(rating['raw_score'], rating['score'])
        self.assertNotIn('passed_checks', rating['rounds'][0])

    def test_v5_business_scores_ties_and_cost_regressions_and_bonus_rewards_savings(self):
        plan, runs, _ = fixture()
        tie = runs['F01'][0]['B']['final']
        tie.update(seconds=10, usage={'input': 100})
        # 第 6 项即使验收同分，用时和输入都比对照组高时仍扣业务分。
        regression = runs['F06'][0]['B']['final']
        regression.update(seconds=12.3, usage={'input': 117})
        gain = runs['F02'][0]['A']['final']
        gain['interventions'] = 2
        runs['F02'][0]['B']['final']['interventions'] = 1
        rating = guide_rating({}, runs, 6, plan=plan, version=5)
        rows = {row['task']: row for row in rating['rounds']}

        self.assertEqual((rating['version'], rating['score'], rating['raw_score'], rating['grade']), (5, 57.86, 57.86, 'C'))
        self.assertEqual((rows['F01']['business_points'], rows['F01']['relative_business_points']), (9.5, .5))
        self.assertEqual((rows['F01']['passed_checks'], rows['F01']['total_checks']), (2, 2))
        self.assertEqual(rows['F01']['bonus_parts'], dict(feedback=0, input=0, time=0))
        self.assertEqual(rows['F02']['bonus_parts'], dict(feedback=.07, input=.15, time=.15))
        self.assertEqual((rows['F06']['business_points'], rows['F06']['cost_deduction']), (9.1, .4))
        self.assertEqual(rows['F06']['bonus_points'], 0)

    def test_v5_comparison_uses_final_business_checks(self):
        plan, runs, _ = fixture()
        first = runs['F01'][0]
        first['A']['final']['checks'] = [False, False]
        first['A']['final']['passed'] = False
        first['B']['first']['checks'] = [False, False]
        second = runs['F02'][0]
        second['B']['final'].update(checks=[True, None], passed=False)

        first_row, second_row, _ = guide_rating({}, runs, 3, plan=plan, version=5)['rounds']
        self.assertEqual((first_row['business_points'], first_row['relative_business_points']), (10, 1))
        self.assertEqual((first_row['bonus_points'], first_row['cost_deduction']), (0, 0))
        self.assertEqual((second_row['business_points'], second_row['relative_business_points']), (4.63, .13))
        self.assertEqual(second_row['bonus_points'], 0)

    def test_v5_s_reserved_bonus_requires_all_observations_and_score_is_never_clipped(self):
        plan, runs, _ = fixture()
        for pairs in runs.values():
            for pair in pairs:
                pair['A']['final']['interventions'] = 1
        complete = guide_rating({}, runs, 9, plan=plan, version=5)
        self.assertEqual((complete['score'], complete['raw_score'], complete['grade'], complete['s_eligible']),
                         (95.5, 95.5, 'S', True))
        self.assertEqual(complete['bonus']['points'], 10)

        runs['F05'][1]['B']['final']['usage']['input'] = 61
        incomplete = guide_rating({}, runs, 9, plan=plan, version=5)
        self.assertEqual((incomplete['score'], incomplete['raw_score'], incomplete['grade'], incomplete['s_eligible']),
                         (89.5, 89.5, 'A', False))
        self.assertEqual(incomplete['evidence_cap'], 94)

    def test_v6_intervention_reduces_business_points_even_when_b_saves_interventions(self):
        plan, runs, _ = fixture()
        first, second, third = (runs[f'F0{i}'][0] for i in (1, 2, 3))
        first['A']['final']['interventions'] = 2
        first['B']['final']['interventions'] = 1
        second['B']['final'].update(interventions=3, seconds=12.3, usage={'input': 117})
        third['B']['final'].update(interventions=1, checks=[False, False], passed=False)

        prior = guide_rating({}, runs, 3, plan=plan, version=5)
        result = guide_rating({}, runs, 3, plan=plan, version=6)
        one, two, three = result['rounds']

        self.assertEqual(result['version'], 6)
        self.assertEqual([item['intervention_deduction'] for item in result['rounds']], [.5, 1, .5])
        self.assertEqual((one['business_points'], one['cost_deduction']), (9, .5))
        self.assertEqual((two['business_points'], two['cost_deduction']), (8.1, 1.4))
        self.assertEqual((three['business_points'], three['cost_deduction']), (0, 0))
        self.assertEqual(result['bonus'], prior['bonus'])
        self.assertEqual((prior['score'], result['score']), (18.97, 17.47))
        self.assertTrue(all('intervention_deduction' not in row for row in prior['rounds']))

    def test_v7_separates_item_scores_and_overall_credit_at_each_checkpoint(self):
        plan, runs, _ = fixture()
        for through, score, item, bonus, max_score in ((3, 28.83, 27.50, 1.33, 31.33),
                                                       (6, 57.67, 55, 2.67, 62.67)):
            with self.subTest(through=through):
                result = guide_rating({}, runs, through, plan=plan)
                self.assertEqual((result['version'], result['score'], result['item_score']), (7, score, item))
                self.assertEqual((result['stage_cap'], result['evidence_cap']), (max_score, max_score))
                self.assertEqual((result['business']['max_points'], result['bonus']['max_points']), (81, 9))
                self.assertEqual((result['overall_bonus']['points'], result['overall_bonus']['max_points']), (bonus, 10))
                self.assertTrue(all(row['business_points'] == 8.50 and row['points'] == 9.17 for row in result['rounds']))

    def test_v7_overall_costs_compare_equal_measured_successful_pairs_and_prorate(self):
        plan, runs, _ = fixture()
        pair = runs['F02'][0]
        pair['A']['final']['usage']['input'] = 400
        pair['B']['final'].update(usage={'input': 360}, seconds=None)
        runs['F03'][0]['A']['final']['passed'] = False
        result = guide_rating({}, runs, 3, plan=plan)

        self.assertEqual(result['overall_bonus']['components'],
                         dict(completion=.33, feedback=.33, input=.09, time=.11, benchmark=0))
        self.assertEqual(result['rounds'][2]['bonus_points'], 0)
        self.assertEqual(result['overall_bonus']['points'], .87)

    def test_v7_reward_for_full_benchmark_is_only_in_overall_bonus(self):
        plan, runs, _ = fixture()
        for pairs in runs.values():
            for pair in pairs:
                pair['A']['final']['interventions'] = 1
        result = guide_rating({}, runs, 9, plan=plan)

        self.assertEqual((result['score'], result['grade'], result['s_eligible']), (95.50, 'S', True))
        self.assertEqual((result['item_score'], result['overall_bonus']['points']), (85.50, 10))
        self.assertEqual(result['overall_bonus']['components']['benchmark'], 6)
        self.assertTrue(all(row['bonus_points'] == 1 for row in result['rounds']))

        runs['F06'][0]['B']['final'].update(interventions=1, usage={'input': 117}, seconds=12.3)
        regressed = guide_rating({}, runs, 9, plan=plan)
        sixth = regressed['rounds'][5]
        self.assertEqual((sixth['business_points'], sixth['cost_deduction'], sixth['bonus_points']), (7.60, .90, 0))
        self.assertEqual((regressed['grade'], regressed['s_eligible'], regressed['evidence_cap']), ('A', False, 94))
        self.assertEqual(regressed['overall_bonus']['components']['benchmark'], 0)
