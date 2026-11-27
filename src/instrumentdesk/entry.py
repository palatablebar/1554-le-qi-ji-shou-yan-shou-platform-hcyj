import argparse
from functools import cache
from json import dumps
from pathlib import Path
from types import SimpleNamespace

from flask import Flask, request, render_template
from flask.views import MethodView
from werkzeug.exceptions import BadRequest, UnsupportedMediaType, RequestEntityTooLarge

from .pipeline import DISPLAY, MODULES, execute, open_fixture, preview
from .release_audit.service import DEFAULT_SEED, build_release_audit

app=Flask(__name__,static_folder='web/static',template_folder='web/templates')
app.config['MAX_CONTENT_LENGTH']=1500000
app.json.sort_keys=False


def limits(capacity=12,strategy='balanced'):
    if type(capacity)!=int or capacity not in range(1,61) or strategy not in ('balanced','focus'):
        raise ValueError('请检查额度和派单选项')
    return SimpleNamespace(capacity=capacity,strategy=strategy)


def public_plan(payload):
    if not isinstance(payload,dict):
        raise ValueError('须为 JSON 对象')
    release_fields={'seed','release_seed','draw_seed','lottery_seed','random_seed',
                    'sample_size','spot_check_size','draws_per_shop','audit_count',
                    'samples_per_shop','shop_sample_size','checks_per_shop'}
    legal={'records','as_of','capacity','strategy',*release_fields} if 'records' in payload else {'capacity','strategy',*release_fields}
    if payload.keys()-legal:
        raise ValueError('单据字段未登记')
    options=limits(payload.get('capacity',12),payload.get('strategy','balanced'))
    seed=next((payload[key] for key in ('release_seed','seed','draw_seed','lottery_seed','random_seed')
               if key in payload), 'instrumentdesk.release-lottery.v1')
    size_keys=('spot_check_size','sample_size','draws_per_shop','audit_count',
               'samples_per_shop','shop_sample_size','checks_per_shop')
    spot_check_size=next((payload[key] for key in size_keys if key in payload),1)
    if 'records' not in payload:
        return preview(options.capacity,options.strategy,release_seed=seed,
                       spot_check_size=spot_check_size)
    return execute(payload['records'],options.capacity,options.strategy,
                   as_of=payload.get('as_of',96),release_seed=seed,
                   spot_check_size=spot_check_size)


class WorkbenchView(MethodView):
    def get(self, stage=None):
        if stage is None:
            return preview()
        paths=[item[0] for item in MODULES]
        release_stage_aliases={'release-audit','release_audit','release-sampling',
                               'release_sampling','spot-check','spot_check'}
        if stage in release_stage_aliases:
            stage='consignment_eval'
        if stage not in paths:
            return {'code':'UNKNOWN_STAGE','message':'没有该环节'},404
        try:
            use=limits(int(request.args.get('capacity','12')),request.args.get('strategy','balanced'))
            seed=request.args.get('seed', request.args.get('release_seed','instrumentdesk.release-lottery.v1'))
            size_text=request.args.get('sample_size', request.args.get('spot_check_size','1'))
            try:
                spot_check_size=int(size_text)
            except (TypeError,ValueError) as exc:
                raise ValueError('抽查数量须为整数') from exc
            dialog=preview(use.capacity,use.strategy,release_seed=seed,
                           spot_check_size=spot_check_size)
            return {**dialog['sections'][paths.index(stage)],'run_id':dialog['run_id']}
        except ValueError as rejected:
            return {'code':'INVALID_BATCH','message':str(rejected)},422

    def post(self):
        try:
            return public_plan(request.get_json())
        except (BadRequest,UnsupportedMediaType):
            return {'code':'INVALID_JSON','message':'无法解析行业单据 JSON'},400
        except ValueError as rejected:
            return {'code':'INVALID_BATCH','message':str(rejected)},422


@app.get('/')
def home():
    return render_template('desk.html',modules=MODULES,display=DISPLAY)


@app.get('/health')
def health():
    return dict(service='instrumentdesk',status='ok')


@app.errorhandler(RequestEntityTooLarge)
def too_large(_):
    return {'code':'PAYLOAD_TOO_LARGE','message':'请分开上传多个班次'},413


class ReleaseAuditView(MethodView):
    def get(self):
        try:
            capacity=int(request.args.get('capacity','12'))
            strategy=request.args.get('strategy','balanced')
            seed=request.args.get('seed','instrumentdesk.release-lottery.v1')
            result=preview(capacity,strategy,release_seed=seed)
            audit=result['release_audit']
            return {**result, **audit, 'full_report': result}
        except ValueError as rejected:
            return {'code':'INVALID_BATCH','message':str(rejected)},422

    def post(self):
        try:
            payload=request.get_json(silent=True)
            if isinstance(payload,list):
                return build_release_audit(payload)
            if not isinstance(payload,dict):
                raise ValueError('须为 JSON 对象')
            direct_keys=('tickets','items','release_tickets','audit_tickets','samples','roster')
            if 'records' not in payload and any(key in payload for key in direct_keys):
                tickets=next(payload[key] for key in direct_keys if key in payload)
                seed=payload.get('seed',payload.get('release_seed',DEFAULT_SEED))
                size=payload.get('sample_size',payload.get('draws_per_shop',1))
                return build_release_audit(
                    tickets,
                    shops=payload.get('shops'),
                    seed=seed,
                    sample_size=size,
                    as_of=payload.get('as_of'),
                    free_slots=payload.get('free_slots',payload.get('available_slots')),
                    capacity=payload.get('capacity'),
                    used_slots=payload.get('used_slots'),
                )
            result=public_plan(payload)
            audit=result['release_audit']
            return {**result, **audit, 'full_report': result}
        except (BadRequest,UnsupportedMediaType):
            return {'code':'INVALID_JSON','message':'无法解析行业单据 JSON'},400
        except (ValueError, TypeError) as rejected:
            return {'code':'INVALID_BATCH','message':str(rejected)},422


handler=WorkbenchView.as_view('workbench')
release_handler=ReleaseAuditView.as_view('release-audit')
app.add_url_rule('/api/instrumentdesk/overview',view_func=handler,methods=['GET'])
app.add_url_rule('/api/instrumentdesk/stages/<stage>',view_func=handler,methods=['GET'])
app.add_url_rule('/api/instrumentdesk/run',view_func=handler,methods=['POST'])
for release_path in ('/api/instrumentdesk/release-audit','/api/instrumentdesk/release_audit',
                     '/api/instrumentdesk/release-estimate','/api/instrumentdesk/release_estimate',
                     '/api/instrumentdesk/release-rate','/api/instrumentdesk/release_rate',
                     '/api/instrumentdesk/release','/api/instrumentdesk/return-rate',
                     '/api/instrumentdesk/spot-check','/api/instrumentdesk/spot_check',
                     '/api/instrumentdesk/spot-checks','/api/instrumentdesk/spot_checks',
                     '/api/instrumentdesk/shift-release','/api/instrumentdesk/shift_release',
                     '/api/instrumentdesk/release-review','/api/instrumentdesk/release_review',
                     '/api/instrumentdesk/sampling','/api/instrumentdesk/lottery'):
    app.add_url_rule(release_path,view_func=release_handler,methods=['GET','POST'])


def cli_evaluate(options):
    request_data={'capacity':options.capacity,'strategy':options.strategy,
                  'seed':options.seed,'sample_size':options.sample_size}
    if options.input:
        request_data.update(open_fixture(options.input))
    return dumps(public_plan(request_data),ensure_ascii=False,indent=2,allow_nan=False)+'\n'


def main():
    parser=argparse.ArgumentParser(description=DISPLAY['title'])
    parser.add_argument('command',choices=('evaluate','serve'))
    parser.add_argument('--port',type=int,default=8000)
    parser.add_argument('--capacity',type=int,default=12)
    parser.add_argument('--strategy',default='balanced')
    parser.add_argument('--seed',default='instrumentdesk.release-lottery.v1')
    parser.add_argument('--sample-size',type=int,default=1)
    parser.add_argument('--input',type=Path)
    parser.add_argument('--output',type=Path)
    options=parser.parse_args()
    if options.command=='serve':
        from waitress import serve
        preview()
        serve(app,host='0.0.0.0',port=options.port,threads=4)
        return
    try:
        rendered=cli_evaluate(options)
        if options.output:
            options.output.write_text(rendered,encoding='utf-8')
        else:
            print(rendered,end='')
    except (ValueError,OSError) as rejected:
        parser.error(str(rejected))


if __name__=='__main__':
    main()
