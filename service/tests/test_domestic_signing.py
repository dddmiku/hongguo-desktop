"""Catch request-body/signature divergence and loss of mobile playback identity."""
import ast,base64,ctypes,gzip,hashlib,io,json,os,re,socket,struct,sys,tempfile,threading,time,types,unittest
from pathlib import Path
from unittest.mock import Mock,patch
from urllib.parse import unquote, urlsplit

ROOT=Path(__file__).resolve().parents[2]
V5SigningError=type('V5SigningError',(RuntimeError,),{})
V5_SECURITY_HEADERS=frozenset(('x-argus','x-gorgon','x-helios','x-khronos','x-ladon','x-medusa'))
TEST_SIGN_TOKEN='a'*64

def v5_response(base_url,body,ts='1800000000',ticket='1800000000003'):
    timestamp=int(ts)
    headers={
        'x-gorgon':'a'*52,'x-helios':base64.b64encode(bytes(36)).decode('ascii'),
        'x-khronos':ts,'x-ladon':base64.b64encode(timestamp.to_bytes(4,'big')).decode('ascii'),
        'x-argus':base64.b64encode(timestamp.to_bytes(4,'little')).decode('ascii'),
        'x-medusa':base64.b64encode(bytes(100)).decode('ascii'),
        'x-ss-req-ticket':ticket}
    if body is not None:
        headers['x-ss-stub']=hashlib.md5(body).hexdigest().upper()
    return {'url':base_url+f'&ts={ts}&_rticket={ticket}','headers':headers}

def v5_namespace(namespace):
    namespace.setdefault('urlsplit',urlsplit)
    namespace.setdefault('unquote',unquote)
    namespace.setdefault('V5SigningError',V5SigningError)
    namespace.setdefault('_V5_SECURITY_HEADERS',V5_SECURITY_HEADERS)
    return namespace

def functions(file,names,namespace):
    tree=ast.parse(file.read_text(encoding='utf-8'))
    names=set(names)
    for node in tree.body:
        if (isinstance(node,ast.Assign) and len(node.targets)==1
                and isinstance(node.targets[0],ast.Name)
                and node.targets[0].id in {
                    '_PLAYBACK_MODEL_QUERY_PATHS','_PLAYBACK_QUERY_KEYS','_PLAYBACK_QUERY_PATHS'}):
            try:
                namespace.setdefault(node.targets[0].id,ast.literal_eval(node.value))
            except (ValueError,TypeError):
                pass
    if names & {'_api_once', 'build_url'}:
        names.update({'identity_snapshot', 'identity_query'})
    if 'get_video_tracks' in names:
        # Preserve actual snapshot/order behavior; only transport and identity
        # are synthetic. Do not replace a new production helper with a no-op.
        names.update({'_api_hosts_ordered','_copy_playback_host_snapshot','playback_host_snapshot'})
        namespace.setdefault('HOST','model-0.example')
        namespace.setdefault('_API_HOSTS',('model-0.example','model-1.example'))
        namespace.setdefault('_api_host_pref',None)
        namespace.setdefault('_PLAYBACK_API_HOSTS',())
        namespace.setdefault('_playback_host_pref',None)
        v5_namespace(namespace)
    definitions={node.name:node for node in tree.body if isinstance(node,ast.FunctionDef)}
    selected=set()
    def collect(name):
        if name in selected or name not in definitions or name in namespace:
            return
        selected.add(name)
        for child in ast.walk(definitions[name]):
            if isinstance(child,ast.Name) and child.id in definitions:
                collect(child.id)
    for name in names:
        collect(name)
    selected_nodes=[node for node in tree.body if isinstance(node,ast.FunctionDef) and node.name in selected]
    namespace.setdefault('re',re);namespace.setdefault('time',time)
    exec(compile(ast.Module(body=selected_nodes,type_ignores=[]),str(file),'exec'),namespace)
    return namespace

class SigningTests(unittest.TestCase):
    def setUp(self):
        self.response=Mock();self.response.json.return_value={'code':0,'data':{}}
        self.sign_posts=[]
        self.local_sign_requests=[]
        def post(url,**kwargs):
            payload=kwargs.get('json') or {}
            self.local_sign_requests.append((url,payload,dict(kwargs.get('headers') or {})))
            response=Mock();response.raise_for_status=Mock()
            if url.endswith('/sign-v5'):
                self.sign_posts.append((url,payload))
                body=base64.b64decode(payload['body_base64']) if 'body_base64' in payload else None
                response.json.return_value=v5_response(payload['url'],body)
            else:
                response.json.return_value={name:'fixture-signature' for name in ('X-Argus','X-Gorgon','X-Khronos')}
            return response
        self.adapter=Mock();self.adapter.post.side_effect=post
        self.http=Mock(return_value=self.response)
        def build_url(path,*args,**kwargs):
            url='https://reading.snssdk.com'+path+'?device_id=1234567890123456'
            if kwargs.get('include_ticket',True):
                now=int(kwargs.get('now_ms') or time.time()*1000)
                url+=f'&ts={now//1000}&_rticket={now}'
            return url
        self.namespace=v5_namespace(functions(ROOT/'service/vendor/hongguo.py',{'sign','sign_v5','_api_once'},{
            'base64':base64,'gzip':gzip,'hashlib':hashlib,'json':json,'time':time,
            'SIGN_SERVERS':['http://127.0.0.1:1'],'SIGN_TOKEN':TEST_SIGN_TOKEN,
            '_next_sign_server':lambda:'http://127.0.0.1:1',
            '_sign_session':lambda:self.adapter,
            'build_url':build_url,
            'CFG':{'session_headers':{}},'_pool':None,'session_loader':None,'http_request':self.http,
            'committed_identity_loader':lambda:{'device_id':'1234567890123456','protocol_profile':{}},
            'SG':types.SimpleNamespace(throttle=Mock(),check_response=Mock()),
            'RiskControlError':type('RiskControlError',(Exception,),{}),
            'AuthExpiredError':type('AuthExpiredError',(Exception,),{})}))

    def test_playback_uses_native_signer_with_the_exact_compressed_body(self):
        body={'dr_scene':'player','mixed_video_id_map':{'1004':['12345678']}}
        self.namespace['_api_once']('POST','/novel/player/multi_video_model/player/v1',body,None)
        sent=self.http.call_args.kwargs
        signer_url,payload,headers=self.local_sign_requests[-1]
        self.assertTrue(signer_url.endswith('/sign'))
        self.assertEqual(base64.b64decode(payload['body_base64']),sent['data'])
        self.assertEqual(json.loads(gzip.decompress(sent['data'])),body)
        self.assertEqual(sent['headers']['content-encoding'],'gzip')
        self.assertEqual(sent['headers']['x-ss-stub'],hashlib.md5(sent['data']).hexdigest().upper())
        self.assertEqual(sent['headers']['x-ss-req-ticket'],payload['url'].split('_rticket=')[-1])
        self.assertTrue(sent['headers']['X-Gorgon'])
        self.assertEqual(headers.get('Authorization'),'Bearer '+TEST_SIGN_TOKEN)

    def test_signs_the_exact_compressed_bytes_sent_to_the_player_route(self):
        self.test_playback_uses_native_signer_with_the_exact_compressed_body()

    def test_player_route_uses_gzip_body_and_current_mobile_headers(self):
        body={'biz_param':{'detail_page_version':0,'device_level':3,'disable_digg_stat':False,
              'need_all_video_definition':True,'need_mp4_align':False,'use_os_player':False,
              'use_server_dns':False,'video_platform':1024},'mixed_video_id_map':{'1004':['12345678']}}
        self.namespace['_api_once']('POST','/novel/player/multi_video_model/v1/',body,None)
        sent=self.http.call_args.kwargs
        signer_url,payload,_headers=self.local_sign_requests[-1]
        self.assertTrue(signer_url.endswith('/sign'))
        self.assertEqual(payload['headers']['x-ss-stub'],sent['headers']['x-ss-stub'])
        self.assertEqual(base64.b64decode(payload['body_base64']),sent['data'])
        self.assertTrue(self.http.call_args.args[1].startswith(
            'https://reading.snssdk.com/novel/player/multi_video_model/v1/?device_id=1234567890123456&ts='))
        self.assertEqual(json.loads(gzip.decompress(sent['data'])),body)
        self.assertEqual(sent['headers']['content-encoding'],'gzip')
        self.assertEqual(sent['headers']['x-ss-stub'],hashlib.md5(sent['data']).hexdigest().upper())
        for key,value in {
            'accept':'application/json; charset=utf-8,application/x-protobuf',
            'accept-encoding':'gzip',
            'content-type':'application/json; charset=utf-8',
            'x-xs-from-web':'0','sdk-version':'2',
            'passport-sdk-version':'5051452','x-vc-bdturing-sdk-version':'4.0.3.cn',
            'x-tt-store-region':'cn-sc','x-tt-store-region-src':'uid','lc':'101',
        }.items():
            self.assertEqual(sent['headers'][key],value)
        self.assertRegex(sent['headers']['x-reading-request'],r'^\d{13}-\d{9}$')
        self.assertNotIn('x-tt-request-tag',sent['headers'])
        self.assertNotIn('x-tt-dt',sent['headers'])
        self.assertEqual(sent['headers']['x-ss-req-ticket'],payload['url'].split('_rticket=')[-1])

    def test_validated_runtime_profile_overrides_only_allowlisted_playback_headers(self):
        self.namespace['_PLAYBACK_PROFILE']={'headers':{
            'lc':'777','x-vc-bdturing-sdk-version':'9.9.9','user-agent':'must-not-apply'}}
        try:
            body={'biz_param':{},'mixed_video_id_map':{'1004':['12345678']}}
            self.namespace['_api_once']('POST','/novel/player/multi_video_model/player/v1',body,None)
            sent=self.http.call_args.kwargs['headers']
            self.assertEqual(sent['lc'],'777')
            self.assertEqual(sent['x-vc-bdturing-sdk-version'],'9.9.9')
            self.assertNotIn('must-not-apply',sent.get('user-agent',''))
        finally:
            self.namespace['_PLAYBACK_PROFILE']={}

    def test_playback_signer_receives_current_install_cookie_not_stale_install_id(self):
        self.namespace['session_loader']=lambda:{'cookie':'fixture-cookie','token':'fixture-'+'session'}
        self.namespace['committed_identity_loader']=lambda:{
            'device_id':'1234567890123456','iid':'2345678901234567','protocol_profile':{}}
        self.namespace['_api_once']('POST','/novel/player/multi_video_model/v1/',{'fixture':True},None)
        sent=self.http.call_args.kwargs
        cookie=sent['headers']['cookie']
        self.assertIn('fixture-cookie',cookie)
        self.assertIn('install_id=2345678901234567',cookie)
        self.assertIn('session',sent['headers']['x-tt-token'])
        _url,payload,_headers=self.local_sign_requests[-1]
        self.assertEqual(payload['headers']['x-ss-stub'],sent['headers']['x-ss-stub'])

    def test_playback_native_signer_failure_is_explicit_and_never_sends_http(self):
        def fail(url,**_kwargs):
            self.sign_posts.append((url,{}))
            raise OSError('fixture unavailable')
        self.adapter.post.side_effect=fail
        with self.assertRaisesRegex(RuntimeError,'unavailable'):
            self.namespace['_api_once']('POST','/novel/player/multi_video_model/v1/',{'fixture':True},None)
        self.http.assert_not_called()
        self.assertEqual(len(self.sign_posts),1)
        self.assertTrue(self.sign_posts[0][0].endswith('/sign'))

    def test_playback_never_uses_portable_v5_signer(self):
        self.namespace['_api_once']('POST','/novel/player/multi_video_model/player/v1',
                                    {'fixture':True},None)
        self.assertEqual(self.sign_posts,[])
        self.assertEqual(len(self.local_sign_requests),1)
        self.assertTrue(self.local_sign_requests[0][0].endswith('/sign'))

    def test_v5_request_validation_rejects_noncanonical_or_duplicate_query(self):
        self.adapter.post.reset_mock()
        for url in (
            'https://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456&resolution=1280%2A2772',
            'https://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456&device_id=1234567890123457',
            'https://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456&ts=1',
            'https://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456&note=%0A',
            'https://reading.snssdk.com/novel/player/video_model/v1/?device_id=0',
        ):
            with self.subTest(url=url), self.assertRaisesRegex(V5SigningError,'Invalid V5 signing request'):
                self.namespace['sign_v5'](url,{})
        self.adapter.post.assert_not_called()

    def test_v5_request_validation_rejects_body_and_stub_mismatch_before_signer(self):
        self.adapter.post.reset_mock()
        url='https://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456'
        with self.assertRaisesRegex(V5SigningError,'Invalid V5 signing request'):
            self.namespace['sign_v5'](url,{'x-ss-stub':'0'*32},b'{}')
        with self.assertRaisesRegex(V5SigningError,'Invalid V5 signing request'):
            self.namespace['sign_v5'](url,{'x-ss-stub':hashlib.md5(b'{}').hexdigest().upper()},None)
        self.adapter.post.assert_not_called()

    def test_non_playback_request_continues_to_use_the_legacy_signer(self):
        self.namespace['_api_once']('GET','/catalog/search',None,None)
        self.assertEqual(self.sign_posts,[])
        self.assertEqual(self.adapter.post.call_args.args[0],'http://127.0.0.1:1/sign')

    def test_search_and_playback_require_committed_identity_but_detail_keeps_active(self):
        active, committed = [], []
        def active_identity():
            active.append(1)
            return {'device_id':'401','iid':'501','protocol_profile':{}}
        def committed_identity():
            committed.append(1)
            return {'device_id':'1234567890123456','iid':'2345678901234567','protocol_profile':{}}
        self.namespace['identity_loader']=active_identity
        self.namespace['committed_identity_loader']=committed_identity
        self.namespace['_api_once']('GET','/reading/bookapi/search/tab/v',None,None)
        self.assertEqual((len(active),len(committed)),(0,1))
        self.namespace['_api_once']('GET','/novel/player/multi_video_detail/v1/',None,None)
        self.assertEqual((len(active),len(committed)),(1,1))
        self.namespace['_api_once']('POST','/novel/player/multi_video_model/v1/',{'fixture':True},None)
        self.assertEqual((len(active),len(committed)),(1,2))

    def test_missing_committed_identity_gate_fails_closed_for_search(self):
        self.namespace['committed_identity_loader']=None
        with self.assertRaises(RuntimeError) as caught:
            self.namespace['_api_once']('GET','/reading/bookapi/search/tab/v',None,None)
        self.assertEqual(getattr(caught.exception,'code',None),'IDENTITY_NOT_COMMITTED')
        self.http.assert_not_called()

    def test_session_is_loaded_per_request_without_persisting_it_in_config(self):
        loader=Mock(side_effect=[{'cookie':'fixture-session'},{}]);self.namespace['session_loader']=loader
        self.namespace['_api_once']('GET','/fixture',None,None)
        self.assertEqual(self.http.call_args.kwargs['headers']['cookie'],'fixture-session')
        self.namespace['_api_once']('GET','/fixture',None,None)
        self.assertNotIn('cookie',self.http.call_args.kwargs['headers'])
        self.assertEqual(self.namespace['CFG']['session_headers'],{})
    def test_empty_signature_is_rejected(self):
        self.adapter.post.side_effect=None
        self.adapter.post.return_value.json.return_value={}
        with self.assertRaisesRegex(RuntimeError,'unavailable'):self.namespace['sign']('https://reading.snssdk.com/fixture',{})

    def test_local_signer_requests_include_bearer_token_without_putting_it_in_payload(self):
        self.namespace['_api_once']('POST','/novel/player/multi_video_model/v1/',{'fixture':True},None)
        self.namespace['_api_once']('GET','/catalog/search',None,None)
        self.assertEqual(len(self.local_sign_requests),2)
        for url,payload,headers in self.local_sign_requests:
            self.assertTrue(url.endswith('/sign-v5') or url.endswith('/sign'))
            self.assertEqual(headers.get('Authorization'),'Bearer '+TEST_SIGN_TOKEN)
            self.assertNotIn(TEST_SIGN_TOKEN,json.dumps(payload))

    def test_v5_allowlist_accepts_only_trusted_domains_and_playback_paths(self):
        valid = (
            'https://api5-normal-sinfonlineb.fqnovel.com/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'https://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456',
            'https://sub.snssdk.com/reading/bookapi/video_tab/multi_video_model/v1/?device_id=1234567890123456',
            'https://fqnovel.com/reading/bookapi/video_tab/video_model/v1/?device_id=1234567890123456',
        )
        for url in valid:
            with self.subTest(valid=url):
                self.assertTrue(self.namespace['_v5_valid_base_url'](url))
        self.adapter.post.reset_mock()
        invalid = (
            'https://attacker.invalid/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'https://evilfqnovel.com/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'https://fqnovel.com.evil.example/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'https://-.fqnovel.com/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'https://user@fqnovel.com/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'http://reading.snssdk.com/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'HTTPS://reading.snssdk.com/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'https://reading.snssdk.com:444/novel/player/multi_video_model/v1/?device_id=1234567890123456',
            'https://reading.snssdk.com/reading/bookapi/search/tab/v?device_id=1234567890123456',
            'https://reading.snssdk.com/novel/player/multi_video_detail/v1/?device_id=1234567890123456',
            'https://reading.snssdk.com/novel/player/multi_video_model/../evil/?device_id=1234567890123456',
            'https://reading.snssdk.com/novel/player/multi_video_model/%2e%2e/evil/?device_id=1234567890123456',
            'https://reading.snssdk.com/novel/player/video_model/v1/?device_id=1234567890123456&x='
            + 'a'*8200,
        )
        for url in invalid:
            with self.subTest(invalid=url[:120]), self.assertRaisesRegex(V5SigningError,'Invalid V5 signing request'):
                self.namespace['sign_v5'](url,{})
        self.adapter.post.assert_not_called()

    def test_legacy_signer_rejects_untrusted_urls_before_local_request(self):
        self.adapter.post.reset_mock()
        for url in (
            'https://attacker.invalid/reading/bookapi/bookmall/tab/v?device_id=1234567890123456',
            'https://fqnovel.com.evil.example/reading/bookapi/bookmall/tab/v',
            'http://reading.snssdk.com/reading/bookapi/bookmall/tab/v',
            'https://user@fqnovel.com/reading/bookapi/bookmall/tab/v',
            'https://fqnovel.com/reading/bookapi/../bookmall/tab/v',
        ):
            with self.subTest(url=url), self.assertRaisesRegex(RuntimeError,'Invalid signing request'):
                self.namespace['sign'](url,{})
        self.adapter.post.assert_not_called()

class SignerPortDiscoveryTests(unittest.TestCase):
    """Windows 11 26H2 reports unreliable dwState for live listeners in
    GetExtendedTcpTable(TCP_TABLE_OWNER_PID_LISTENER); see issues #1/#3.
    Discovery must match by PID only and fall back to the signer stdout port."""

    def load_gateway_symbols(self):
        source=(ROOT/'service/gateway.py').read_text(encoding='utf-8')
        tree=ast.parse(source)
        wanted={'owned_listener'}
        body=[node for node in tree.body
              if (isinstance(node,ast.FunctionDef) and node.name in wanted)
              or (isinstance(node,ast.ClassDef) and node.name=='TcpRow')]
        namespace={'socket':socket,'struct':struct,'ctypes':ctypes}
        exec(compile(ast.Module(body=body,type_ignores=[]),str(ROOT/'service/gateway.py'),'exec'),namespace)
        return namespace

    def test_listener_rows_match_by_pid_without_state_filter(self):
        source=(ROOT/'service/gateway.py').read_text(encoding='utf-8')
        self.assertNotIn('row.state == 2', source)
        self.assertIn('if row.pid == pid:', source)

    def fake_table(self,row):
        """Emulate GetExtendedTcpTable: a size query then a full-table copy."""
        row_bytes=bytes(memoryview(row).cast('B'))
        payload=struct.pack('<I',1)+row_bytes
        def query(buffer,size_ref,send,af,class_id,flags):
            size_ptr=ctypes.cast(size_ref,ctypes.POINTER(ctypes.c_uint32))
            size_ptr.contents.value=len(payload)
            if buffer is None:
                return 0
            ctypes.memmove(buffer,payload,len(payload))
            return 0
        return query

    def with_fake_table(self,row,action):
        fake=types.SimpleNamespace(GetExtendedTcpTable=self.fake_table(row))
        original=ctypes.WinDLL
        ctypes.WinDLL=lambda *args, **kwargs: fake
        try:
            return action()
        finally:
            ctypes.WinDLL=original

    def test_owned_listener_accepts_state_zero_listener_rows(self):
        namespace=self.load_gateway_symbols()
        row=namespace['TcpRow']()
        row.state=0; row.address=struct.unpack('=I',socket.inet_aton('127.0.0.1'))[0]; row.port=socket.htons(45678)
        row.remote_address=0; row.remote_port=0; row.pid=4242
        result=self.with_fake_table(row,lambda: namespace['owned_listener'](4242))
        self.assertEqual(result,45678)

    def test_owned_listener_rejects_non_loopback_rows(self):
        namespace=self.load_gateway_symbols()
        row=namespace['TcpRow']()
        row.state=0; row.address=struct.unpack('=I',socket.inet_aton('192.168.1.5'))[0]; row.port=socket.htons(45678)
        row.remote_address=0; row.remote_port=0; row.pid=4242
        with self.assertRaisesRegex(RuntimeError,'loopback'):
            self.with_fake_table(row,lambda: namespace['owned_listener'](4242))

    def test_startup_uses_table_then_stdout_fallback_with_tcp_probe(self):
        source=(ROOT/'service/gateway.py').read_text(encoding='utf-8')
        self.assertIn('owned_listener(self.process.pid) or self.stdout_port', source)
        # The signer exposes only /sign, so readiness is a TCP connect, never an HTTP health route.
        self.assertIn('socket.create_connection(("127.0.0.1", port), timeout=2)', source)
        self.assertNotIn('urlopen(candidate', source)

    def test_parent_watch_reads_stdin_without_buffered_reader(self):
        source=(ROOT/'service/gateway.py').read_text(encoding='utf-8')
        self.assertNotIn('sys.stdin.buffer.read(1)', source)
        self.assertIn('while os.read(0, 1):', source)


class SignerRecoveryTests(unittest.TestCase):
    def gateway(self):
        path = str(ROOT / 'service')
        if path not in sys.path:
            sys.path.insert(0, path)
        import gateway
        return gateway

    def test_exit_codes_become_fixed_anonymous_diagnostics(self):
        gateway = self.gateway()
        self.assertEqual(gateway.signer_exit_event(70), 'signer_exit_code_70')
        self.assertEqual(gateway.signer_exit_event(3221225477), 'signer_exit_code_3221225477')
        self.assertEqual(gateway.signer_exit_event(-1073741819), 'signer_exit_code_3221225477')
        self.assertEqual(gateway.signer_exit_event(-9), 'signer_exit_signal_9')
        self.assertEqual(gateway.signer_exit_event(None), 'signer_exit_unknown')
        self.assertEqual(gateway.signer_exit_event('not-a-code'), 'signer_exit_unknown')

    def test_signer_token_is_installed_in_memory_and_never_exported_to_environment(self):
        gateway = self.gateway()
        sdk = types.SimpleNamespace(SIGN_SERVERS=['http://127.0.0.1:1'], _sign_rr_lock=threading.Lock())
        provider = types.SimpleNamespace(sdk=sdk)
        token = 'b' * 64
        previous_server = os.environ.get('SIGN_SERVER')
        previous_token = os.environ.get('SIGN_TOKEN')
        try:
            self.assertEqual(gateway.set_signer_url(provider, 'http://127.0.0.1:23456/', token),
                             'http://127.0.0.1:23456')
            self.assertEqual(sdk.SIGN_SERVERS, ['http://127.0.0.1:23456'])
            self.assertEqual(sdk.SIGN_TOKEN, token)
            for rejected in ('', 'A' * 64, 'b' * 63, 'b' * 65, 'not-a-token'):
                with self.subTest(rejected=rejected[:8]), self.assertRaises(ValueError):
                    gateway.set_signer_url(provider, 'http://127.0.0.1:23456', rejected)
                self.assertEqual(sdk.SIGN_SERVERS, ['http://127.0.0.1:23456'])
                self.assertEqual(sdk.SIGN_TOKEN, token)
            if previous_token is None:
                self.assertNotIn('SIGN_TOKEN', os.environ)
            else:
                self.assertEqual(os.environ['SIGN_TOKEN'], previous_token)
            self.assertNotIn(token, os.environ.values())
        finally:
            if previous_server is None:
                os.environ.pop('SIGN_SERVER', None)
            else:
                os.environ['SIGN_SERVER'] = previous_server
            if previous_token is None:
                os.environ.pop('SIGN_TOKEN', None)
            else:
                os.environ['SIGN_TOKEN'] = previous_token

    def test_owned_signer_passes_fresh_token_only_on_stdin(self):
        gateway = self.gateway()
        class FakeStdin:
            def __init__(self):
                self.data = bytearray(); self.closed = False
            def write(self, data):
                self.data.extend(data); return len(data)
            def flush(self):
                pass
            def close(self):
                self.closed = True
        class FakeProcess:
            def __init__(self, port):
                self.pid = 4242; self.stdin = FakeStdin()
                self.stdout = io.BytesIO(('SIGNER_READY 127.0.0.1:%d\n' % port).encode('ascii'))
                self.running = True
            def poll(self):
                return None if self.running else 0
            def terminate(self):
                self.running = False
            def wait(self, timeout=None):
                return 0 if not self.running else None
        class FakeConnection:
            def __enter__(self): return self
            def __exit__(self, *_args): return False
        processes = [FakeProcess(45678), FakeProcess(45679)]
        previous_data = os.environ.get('HG_DATA_DIR')
        try:
            (ROOT / '_work').mkdir(exist_ok=True)
            with tempfile.TemporaryDirectory(dir=str(ROOT / '_work')) as work:
                runtime = Path(work) / 'runtime'
                data = Path(work) / 'data'
                for relative in (
                    'jre/bin/java.exe', 'sign/unidbg-sign.jar', 'sign/domestic-sign.jar',
                    'capture/domestic/libmetasec_ml.so', 'capture/domestic/libc++_shared.so',
                    'capture/domestic/sdk-metadata.bin',
                ):
                    path = runtime / relative
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_bytes(b'fixture')
                os.environ['HG_DATA_DIR'] = str(data)
                signer = gateway.OwnedSigner(runtime)
                with patch.object(gateway.subprocess, 'Popen', side_effect=processes) as popen, \
                     patch.object(gateway, 'owned_listener', side_effect=[45678, 45679]), \
                     patch.object(gateway.socket, 'create_connection', return_value=FakeConnection()):
                    first_url = signer.start(threading.Event())
                    first_token = signer.token
                    self.assertEqual(first_url, 'http://127.0.0.1:45678')
                    self.assertRegex(first_token, r'^[0-9a-f]{64}$')
                    self.assertEqual(bytes(processes[0].stdin.data), (first_token + '\n').encode('ascii'))
                    self.assertTrue(processes[0].stdin.closed)
                    second_url = signer.start(threading.Event())
                    second_token = signer.token
                    self.assertEqual(second_url, 'http://127.0.0.1:45679')
                    self.assertRegex(second_token, r'^[0-9a-f]{64}$')
                    self.assertNotEqual(first_token, second_token)
                    self.assertEqual(bytes(processes[1].stdin.data), (second_token + '\n').encode('ascii'))
                    self.assertTrue(processes[1].stdin.closed)
                    for index, call in enumerate(popen.call_args_list):
                        command = ' '.join(str(part) for part in call.args[0])
                        token = (first_token, second_token)[index]
                        self.assertNotIn(token, command)
                        self.assertNotIn(token, repr(call.kwargs))
                        self.assertEqual(call.kwargs.get('stdin'), gateway.subprocess.PIPE)
                    self.assertNotIn(first_token, os.environ.values())
                    self.assertNotIn(second_token, os.environ.values())
                    signer.close()
                    self.assertIsNone(signer.token)
        finally:
            if previous_data is None:
                os.environ.pop('HG_DATA_DIR', None)
            else:
                os.environ['HG_DATA_DIR'] = previous_data

    def test_provider_installs_signer_token_before_identity_worker_starts(self):
        gateway = self.gateway()
        provider_module = sys.modules[gateway.Provider.__module__]
        token = 'd' * 64
        signer_url = 'http://127.0.0.1:23456'
        sdk = types.SimpleNamespace(_API_HOSTS=(), SIGN_SERVERS=[], SIGN_TOKEN='')
        account = types.SimpleNamespace()
        seen = {}
        original_import = provider_module.importlib.import_module
        class FakeIdentityWorker:
            def __init__(self, *_args, **_kwargs):
                pass
            def start(self):
                seen['token'] = sdk.SIGN_TOKEN
                seen['servers'] = list(sdk.SIGN_SERVERS)
            def close(self):
                pass
        def fake_import(name, *args, **kwargs):
            if name == 'vendor.hongguo': return sdk
            if name == 'vendor.desktop_account': return account
            return original_import(name, *args, **kwargs)
        (ROOT / '_work').mkdir(exist_ok=True)
        with tempfile.TemporaryDirectory(dir=str(ROOT / '_work')) as work:
            root = Path(work)
            data = root / 'data'
            runtime = root / 'runtime'
            vault = Mock()
            vault.return_value.load.side_effect = dict
            registrar = types.SimpleNamespace(available=lambda: True, close=Mock())
            with patch.dict(os.environ), \
                 patch.object(provider_module.importlib, 'import_module', side_effect=fake_import), \
                 patch.object(provider_module, 'SessionVault', vault), \
                 patch.object(provider_module, 'OfficialWebSearch', return_value=Mock()), \
                 patch.object(provider_module, 'cached_playback_hosts', return_value=()), \
                 patch.object(provider_module, 'CandidateValidator', return_value=Mock(commit_guard=Mock())), \
                 patch.object(provider_module, 'DeviceRegistrar', return_value=registrar), \
                 patch.object(provider_module, 'IdentityWorker', FakeIdentityWorker), \
                 patch.object(provider_module.threading.Thread, 'start'):
                app = provider_module.Provider.from_runtime(data, runtime, signer_url, token)
                try:
                    self.assertEqual(seen['token'], token)
                    self.assertEqual(seen['servers'], [signer_url])
                    self.assertEqual(app.sdk.SIGN_TOKEN, token)
                    self.assertEqual(app.sdk.SIGN_SERVERS, [signer_url])
                finally:
                    app.close()
                with self.assertRaisesRegex(ValueError, 'Invalid signer authorization'):
                    provider_module.Provider.from_runtime(data, runtime, signer_url, 'A' * 64)

    def test_restarted_signer_endpoint_must_be_loopback_http(self):
        gateway = self.gateway()
        sdk = types.SimpleNamespace(SIGN_SERVERS=['http://127.0.0.1:1'], _sign_rr_lock=threading.Lock())
        provider = types.SimpleNamespace(sdk=sdk)
        previous = os.environ.get('SIGN_SERVER')
        try:
            self.assertEqual(gateway.set_signer_url(provider, 'http://127.0.0.1:23456/'),
                             'http://127.0.0.1:23456')
            self.assertEqual(sdk.SIGN_SERVERS, ['http://127.0.0.1:23456'])
            self.assertEqual(os.environ['SIGN_SERVER'], 'http://127.0.0.1:23456')
            for rejected in (
                'http://192.168.1.5:23456', 'https://127.0.0.1:23456', 'http://localhost:23456',
                'http://127.0.0.1:0', 'http://127.0.0.1:70000', 'http://user@127.0.0.1:23456',
                'http://127.0.0.1:23456/path', 'http://127.0.0.1:23456?query=1',
            ):
                with self.subTest(rejected=rejected), self.assertRaises(ValueError):
                    gateway.set_signer_url(provider, rejected)
                self.assertEqual(sdk.SIGN_SERVERS, ['http://127.0.0.1:23456'])
        finally:
            if previous is None:
                os.environ.pop('SIGN_SERVER', None)
            else:
                os.environ['SIGN_SERVER'] = previous

    def test_watchdog_restarts_once_and_rewrites_loopback_url(self):
        gateway = self.gateway()
        class FakeSigner:
            starts = 0
            running = False
            def alive(self): return self.running
            def exit_code(self): return 70
            def start(self, stop):
                self.starts += 1
                self.running = True
                return 'http://127.0.0.1:49152'
            def close(self): self.running = False
        signer = FakeSigner()
        stop, events, urls = threading.Event(), [], []
        def report(event):
            events.append(event)
            if event == 'signer_restarted':
                stop.set()
        watchdog = gateway.SignerWatchdog(
            signer, urls.append, report,
            delays=(0.001, 0.002, 0.003), poll_interval=0.001,
        )
        self.assertTrue(watchdog.run(stop))
        self.assertEqual(signer.starts, 1)
        self.assertEqual(urls, ['http://127.0.0.1:49152'])
        self.assertEqual(events, ['signer_exit_code_70', 'signer_restarted'])

    def test_watchdog_has_bounded_backoff_and_reports_terminal_unavailable(self):
        gateway = self.gateway()
        class DeadSigner:
            starts = 0
            def alive(self): return False
            def exit_code(self): return 3221225477
            def start(self, stop):
                self.starts += 1
                raise gateway.SignerStartError('runtime_missing')
            def close(self): pass
        signer, events = DeadSigner(), []
        watchdog = gateway.SignerWatchdog(
            signer, lambda url: None, events.append,
            delays=(0.001, 0.001, 0.001), poll_interval=0.001,
        )
        self.assertFalse(watchdog.run(threading.Event()))
        self.assertEqual(signer.starts, 3)
        self.assertEqual(events, [
            'signer_exit_code_3221225477',
            'signer_restart_failed_runtime_missing',
            'signer_restart_failed_runtime_missing',
            'signer_restart_failed_runtime_missing',
            'signer_unavailable',
        ])

    def test_watchdog_closes_rejected_non_loopback_restart_endpoint(self):
        gateway = self.gateway()
        class FakeSigner:
            starts = 0
            closed = 0
            running = False
            def alive(self): return self.running
            def exit_code(self): return 70
            def start(self, stop):
                self.starts += 1
                self.running = True
                return 'http://192.168.1.9:49152'
            def close(self):
                self.closed += 1
                self.running = False
        signer, events = FakeSigner(), []
        sdk = types.SimpleNamespace(SIGN_SERVERS=['http://127.0.0.1:1'], _sign_rr_lock=threading.Lock())
        provider = types.SimpleNamespace(sdk=sdk)
        watchdog = gateway.SignerWatchdog(
            signer, lambda url: gateway.set_signer_url(provider, url), events.append,
            delays=(0.001, 0.001), poll_interval=0.001,
        )
        self.assertFalse(watchdog.run(threading.Event()))
        self.assertEqual(signer.starts, 2)
        self.assertEqual(signer.closed, 2)
        self.assertEqual(sdk.SIGN_SERVERS, ['http://127.0.0.1:1'])
        self.assertEqual(events, [
            'signer_exit_code_70',
            'signer_restart_failed_endpoint_rejected',
            'signer_restart_failed_endpoint_rejected',
            'signer_unavailable',
        ])


class PlaybackQueryTests(unittest.TestCase):
    """A zero-byte HTTP 200 from player routes is caused by a missing
    nonempty manifest_version_code. Verified by same-identity A/B: absent or
    empty -> 0 bytes; any nonempty value -> real model. The value is not
    compared by upstream."""

    def build(self, base_query, path='/novel/player/video_model/v1', now_ms=1234000):
        namespace = functions(ROOT/'service/vendor/hongguo.py', {'build_url'}, {
            'CFG': {'base_query': dict(base_query)}, '_pool': None, 'HOST': 'model-0.example',
            'requests': types.SimpleNamespace(utils=types.SimpleNamespace(quote=__import__('urllib.parse', fromlist=['quote']).quote)),
            'time': time, '_hq_ensure_iid': lambda: None,
            '_PLAYBACK_QUERY_PATHS': ('/novel/player/',)})
        return namespace['build_url'](path, now_ms=now_ms, canonical_query=True)

    def test_player_route_gains_nonempty_manifest_version_code(self):
        url = self.build({'aid': '8662', 'version_code': '73932'})
        self.assertIn('manifest_version_code=73932', url)

    def test_existing_manifest_version_code_is_preserved(self):
        url = self.build({'aid': '8662', 'version_code': '73932', 'manifest_version_code': '111'})
        self.assertIn('manifest_version_code=111', url)
        self.assertNotIn('manifest_version_code=73932', url)

    def test_empty_manifest_version_code_is_replaced(self):
        url = self.build({'aid': '8662', 'version_code': '73932', 'manifest_version_code': ''})
        self.assertIn('manifest_version_code=73932', url)

    def test_non_player_route_query_is_unchanged(self):
        url = self.build({'aid': '8662', 'version_code': '73932'}, path='/reading/bookapi/book/v1')
        self.assertNotIn('manifest_version_code', url)

    def test_playback_query_uses_shared_second_and_millisecond_ticket(self):
        url = self.build({'aid': '8662', 'version_code': '73932'}, now_ms=1234567)
        self.assertTrue(url.endswith('&ts=1234&_rticket=1234567'))

    def test_playback_query_restricts_keys_and_encodes_resolution(self):
        url = self.build({'resolution': '1280*2772', 'note': "!*'()"})
        self.assertIn('resolution=1280*2772', url)
        self.assertNotIn('note=', url)

    def test_playback_base_url_omits_ticket_when_requested(self):
        namespace = functions(ROOT/'service/vendor/hongguo.py', {'build_url'}, {
            'CFG': {'base_query': {'aid': '8662', 'version_code': '73932', 'resolution': '1280*2772'}}, '_pool': None,
            'HOST': 'model-0.example',
            'requests': types.SimpleNamespace(utils=types.SimpleNamespace(quote=__import__('urllib.parse', fromlist=['quote']).quote)),
            'time': time, '_hq_ensure_iid': lambda: None,
            '_PLAYBACK_QUERY_PATHS': ('/novel/player/',)})
        url = namespace['build_url']('/novel/player/multi_video_model/v1/', include_ticket=False,
                                     canonical_query=True)
        self.assertEqual(url, 'https://model-0.example/novel/player/multi_video_model/v1/'
                              '?aid=8662&version_code=73932&manifest_version_code=73932&resolution=1280*2772')


class ModelRouteTests(unittest.TestCase):
    @staticmethod
    def namespace(api):
        upstream=type('UpstreamResponseError',(Exception,),{})
        return functions(ROOT/'service/vendor/hongguo.py',{'get_video_tracks'},{'json':json,'api':api,
            'video_model_tracks':lambda value:value.get('video_list',[]),
            'SG':types.SimpleNamespace(cache_get=lambda key:None,cache_key=lambda *args:args,cache_set=Mock()),
            'RiskControlError':type('RiskControlError',(Exception,),{}),'AuthExpiredError':type('AuthExpiredError',(Exception,),{}),
            'V5SigningError':V5SigningError,
            'UpstreamResponseError':upstream,
            '_HQEmptyResponse':type('EmptyResponse',(),{'status_code':200,'content':b''})})

    def test_captured_player_route_is_primary_and_selected_for_the_requested_video_only(self):
        vid='12345678';model={'video_list':[{'main_url':'https://cdn.example/video.mp4'}]}
        api=Mock(return_value={'data':{'1004':{vid:{'video_model':json.dumps(model)},'87654321':{'video_model':json.dumps(model)}}}})
        namespace=self.namespace(api)
        result=namespace['get_video_tracks']([vid],force=True)
        self.assertEqual(set(result),{vid});api.assert_called_once()
        self.assertEqual(api.call_args.args,('POST','/novel/player/multi_video_model/player/v1'))
        self.assertEqual(api.call_args.kwargs['body']['mixed_video_id_map'],{'1004':[vid]})
        self.assertEqual(api.call_args.kwargs['body']['dr_scene'],'player')
        self.assertEqual(api.call_args.kwargs['body']['biz_param'],{
            'detail_page_version':0,'device_level':3,'disable_digg_stat':False,
            'disable_video_relate_book':False,
            'need_all_video_definition':True,'need_mp4_align':False,'use_os_player':False,
            'use_server_dns':True,'use_server_dns_scene':'cold_start_stage',
            'video_platform':1024})

    def test_v5_signer_failure_is_fatal_and_does_not_scan_fallback_contracts(self):
        api=Mock(side_effect=V5SigningError('Owned V5 signing service is unavailable'))
        namespace=self.namespace(api)
        with self.assertRaises(V5SigningError):
            namespace['get_video_tracks'](['12345678'],force=True)
        api.assert_called_once()

    def test_pending_identity_is_fatal_and_never_turns_playback_into_empty_model(self):
        pending=RuntimeError('Committed device identity is unavailable')
        pending.code='IDENTITY_NOT_COMMITTED'
        api=Mock(side_effect=pending)
        namespace=self.namespace(api)
        with self.assertRaises(RuntimeError) as caught:
            namespace['get_video_tracks'](['12345678'],force=True)
        self.assertEqual(getattr(caught.exception,'code',None),'IDENTITY_NOT_COMMITTED')
        api.assert_called_once()

    def test_single_video_route_accepts_explicit_content_type_and_exact_episode(self):
        vid='12345678';model={'video_list':[{'main_url':'https://cdn.example/video.mp4'}]}
        upstream=type('UpstreamResponseError',(Exception,),{})
        api=Mock(side_effect=lambda method,path,**options:
            ({'code':0,'data':{'video_model':model}} if path=='/novel/player/video_model/v1/'
             else (_ for _ in ()).throw(upstream('empty'))))
        namespace=self.namespace(api)
        result=namespace['get_video_tracks']([vid],force=True,content_type='comic_series')
        self.assertEqual(result[vid][0]['main_url'],'https://cdn.example/video.mp4')
        paths=[call.args[1] for call in api.call_args_list]
        self.assertEqual(paths,['/novel/player/multi_video_model/player/v1',
                                '/novel/player/multi_video_model/v1/',
                                '/novel/player/video_model/v1/'])
        self.assertEqual(api.call_args.kwargs['body'],{
            'video_id':vid,'content_type':1004,'biz_param':{
                'detail_page_version':0,'device_level':3,'disable_digg_stat':False,
                'disable_video_relate_book':False,'from_video_id':'',
                'need_all_video_definition':True,'need_mp4_align':False,'source':1,
                'use_os_player':False,'use_server_dns':False,'video_platform':3}})

    def test_empty_current_player_response_falls_back_to_signed_video_tab_for_same_episode(self):
        vid='12345678';model={'video_list':[{'main_url':'https://cdn.example/video.mp4'}]}
        upstream=type('UpstreamResponseError',(Exception,),{});empty=upstream('empty')
        api=Mock(side_effect=lambda method,path,**options:
            ({'code':0,'data':{'video_model_data':{vid:{'video_model':json.dumps(model)}}}}
             if path=='/reading/bookapi/video_tab/multi_video_model/v1/' else (_ for _ in ()).throw(empty)))
        namespace=self.namespace(api)
        result=namespace['get_video_tracks']([vid],force=True)
        self.assertEqual(result[vid][0]['main_url'],'https://cdn.example/video.mp4')
        self.assertEqual(api.call_count,4)
        self.assertEqual(api.call_args.args,('GET','/reading/bookapi/video_tab/multi_video_model/v1/'))
        self.assertTrue(api.call_args.kwargs.get('signed',True))
        self.assertEqual(api.call_args.kwargs['extra_query'],{
            'video_id':vid,'video_id_type':'0','device_level':'1','need_all_video_definition':'1',
            'need_mp4_align':'0','use_os_player':'0','video_platform':'1024','source':'0','from_video_id':''})

    def test_video_tab_fallback_accepts_legacy_episode_map_with_decoded_model(self):
        vid='12345678';model={'video_list':[{'main_url':'https://cdn.example/video.mp4'}]}
        upstream=type('UpstreamResponseError',(Exception,),{});empty=upstream('empty')
        api=Mock(side_effect=lambda method,path,**options:
            ({'code':0,'data':{vid:{'video_model':model}}}
             if path=='/reading/bookapi/video_tab/multi_video_model/v1/' else (_ for _ in ()).throw(empty)))
        namespace=self.namespace(api)
        result=namespace['get_video_tracks']([vid],force=True)
        self.assertEqual(result[vid][0]['main_url'],'https://cdn.example/video.mp4')

    def test_video_tab_fallback_never_substitutes_another_episode(self):
        requested='12345678';other='87654321'
        model={'video_list':[{'main_url':'https://cdn.example/other-episode.mp4'}]}
        upstream=type('UpstreamResponseError',(Exception,),{});empty=upstream('empty')
        def api(method,path,**options):
            if path=='/reading/bookapi/video_tab/multi_video_model/v1/':
                return {'code':0,'data':{'video_model_data':{other:{'video_model':json.dumps(model)}}}}
            if path=='/reading/bookapi/video_tab/video_model/v1/':
                return {'code':0,'data':{}}
            raise empty
        namespace=self.namespace(api)
        with self.assertRaises(namespace['UpstreamResponseError']):
            namespace['get_video_tracks']([requested],force=True)

    def test_runtime_manifest_route_order_and_path_override_builtin_order(self):
        vid='12345678';model={'video_list':[{'main_url':'https://cdn.example/video.mp4'}]}
        api=Mock(return_value={'code':0,'data':{'video_model':model}})
        namespace=self.namespace(api)
        namespace['_PLAYBACK_ROUTES']=[
            {'id':'single-first','kind':'single','method':'POST','path':'/novel/player/video_model/v9/'},
            {'id':'player','kind':'player_bucket','method':'POST','path':'/novel/player/multi_video_model/player/v1'},
        ]
        result=namespace['get_video_tracks']([vid],force=True)
        self.assertEqual(result[vid][0]['main_url'],'https://cdn.example/video.mp4')
        api.assert_called_once()
        self.assertEqual(api.call_args.args,('POST','/novel/player/video_model/v9/'))

    def test_successful_route_is_learned_ahead_of_failed_route_on_next_call(self):
        vid='12345678';model={'video_list':[{'main_url':'https://cdn.example/video.mp4'}]}
        upstream=type('UpstreamResponseError',(Exception,),{})
        def route_call(method,path,**options):
            if path=='/novel/player/video_model/v1/':
                return {'code':0,'data':{'video_model':model}}
            raise upstream('empty')
        api=Mock(side_effect=route_call)
        namespace=self.namespace(api)
        namespace['_PLAYBACK_ROUTES']=[
            {'id':'player','kind':'player_bucket','method':'POST','path':'/novel/player/multi_video_model/player/v1'},
            {'id':'single','kind':'single','method':'POST','path':'/novel/player/video_model/v1/'},
        ]
        namespace['_playback_route_health']={}
        namespace['get_video_tracks']([vid],force=True)
        first=[call.args[1] for call in api.call_args_list]
        api.reset_mock()
        namespace['get_video_tracks']([vid],force=True)
        second=[call.args[1] for call in api.call_args_list]
        self.assertEqual(first,['/novel/player/multi_video_model/player/v1','/novel/player/video_model/v1/'])
        self.assertEqual(second,['/novel/player/video_model/v1/'])

    def test_configure_playback_runtime_installs_validated_data_and_resets_route_health(self):
        namespace=functions(ROOT/'service/vendor/hongguo.py',{'configure_playback_runtime'},{
            '_PLAYBACK_API_HOSTS':[],'_PLAYBACK_ROUTES':[],'_PLAYBACK_PROFILE':{},
            '_playback_route_health':{'old':{'successAt':1}}})
        routes=[{'id':'single','kind':'single','method':'POST','path':'/novel/player/video_model/v2/'}]
        self.assertTrue(namespace['configure_playback_runtime']({
            'playbackHosts':['api5-normal-sinfonlinec.fqnovel.com'],
            'playbackRoutes':routes,
            'playbackProfile':{'versionCode':'75132','headers':{'lc':'101'}}}))
        self.assertEqual(namespace['_PLAYBACK_API_HOSTS'],['api5-normal-sinfonlinec.fqnovel.com'])
        self.assertEqual(namespace['_PLAYBACK_ROUTES'],routes)
        self.assertEqual(namespace['_PLAYBACK_PROFILE']['versionCode'],'75132')
        self.assertEqual(namespace['_playback_route_health'],{})

class PassportSigningTests(unittest.TestCase):
    def test_form_body_is_signed_with_its_actual_digest(self):
        signer=Mock(return_value={});http=Mock(return_value=object())
        namespace=functions(ROOT/'service/vendor/desktop_account.py',{'_call'},{
            'H':types.SimpleNamespace(build_url=lambda *args, **kwargs:'https://reading.snssdk.com/fixture',sign=signer,http_request=http,
                                     identity_snapshot=lambda:{}),
            'passport_query':lambda snapshot=None:{},'_headers':lambda session:{},'PASSPORT_UA':'synthetic-user-agent',
            'PASSPORT_BODY_FIELDS':set(),
            'hashlib':hashlib,'time':time,'re':re,'os':types.SimpleNamespace(environ={})})
        namespace['_call']('POST','/fixture',form='field=fixture',passport=True)
        sent=http.call_args.kwargs
        self.assertEqual(signer.call_args.args[2],sent['data'])
        self.assertEqual(sent['headers']['x-ss-stub'],hashlib.md5(sent['data']).hexdigest().upper())

class BuildAndHardeningContractTests(unittest.TestCase):
    def test_domestic_builder_cleans_workspace_release_compiles_and_checks_java8_bytecode(self):
        source=(ROOT/'tools/build-domestic-signer.py').read_text(encoding='utf-8')
        self.assertIn('shutil.rmtree(classes)',source)
        self.assertIn('major >= 9',source)
        self.assertIn("['--release', '8']",source)
        self.assertIn("['-source', '8', '-target', '8']",source)
        self.assertIn("struct.unpack('>H', raw[6:8])[0] != 52",source)
        self.assertIn("relative.endswith('Test.class')",source)
        self.assertIn("'unidbg' in relative.lower()",source)
        self.assertIn('native/sign/src/com/hongguo/sign',source)

    def test_v5_endpoint_only_catches_expected_failures(self):
        source=(ROOT/'native/sign/src/com/hongguo/sign/V5SigningEndpoint.java').read_text(encoding='utf-8')
        self.assertNotIn('catch (Throwable',source)
        self.assertIn('catch (InvalidRequest',source)
        self.assertIn('catch (IOException',source)
        self.assertIn('catch (IllegalStateException',source)

    def test_runtime_bootstrap_passes_signer_token_before_background_identity(self):
        gateway=(ROOT/'service/gateway.py').read_text(encoding='utf-8')
        provider=(ROOT/'service/provider.py').read_text(encoding='utf-8')
        diagnostic=(ROOT/'tools/diagnose-progress-replay.py').read_text(encoding='utf-8')
        self.assertIn('Provider.from_runtime(data, runtime, signer_url, signer.token)',gateway)
        self.assertIn('Provider.from_runtime(WORK,RUNTIME,endpoint,signer.token)',diagnostic)
        self.assertIn('sdk.SIGN_TOKEN = signer_token',provider)
        self.assertLess(provider.index('sdk.SIGN_TOKEN = signer_token'),
                        provider.index('worker.start()'))

if __name__=='__main__':unittest.main()
