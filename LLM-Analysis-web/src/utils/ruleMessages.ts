/**
 * Chinese descriptions for Semgrep rule messages.
 *
 * Semgrep rules ship English `message` strings, which are stored verbatim in
 * `evidence.json`.  The UI shows them in the evidence-chain "说明" column, so
 * translate them by `rule_id` at display time.  This keeps stored artifacts and
 * evaluation metrics untouched while covering old runs as well as new ones.
 * Unknown rules fall back to their original message.
 */
const RULE_MESSAGE_ZH: Record<string, string> = {
  // Custom demo rules
  'java-empty-catch': '空的 catch 代码块吞掉了异常；至少应记录日志或重新抛出',
  'java-hardcoded-secret': '检测到硬编码口令或密钥；请改用环境变量或密钥管理服务',
  'java-print-stack-trace': 'printStackTrace 会泄露调用栈；请改为记录到受控的日志输出',
  'java-system-out': '直接使用 System.out 输出；请改用日志框架',

  // Android
  'java.android.best-practice.manifest-usesCleartextTraffic-ignored-by-nsc':
    'Android 清单同时配置了 android:usesCleartextTraffic 和网络安全配置；存在网络安全配置时，Android 7（API 24）及以上会忽略 usesCleartextTraffic 指令',
  'java.android.best-practice.manifest-usesCleartextTraffic-true':
    'Android 清单允许明文（未加密）连接；请评估必要性，如无必要请关闭',
  'java.android.best-practice.nsc-allows-plaintext-traffic':
    '网络安全配置允许明文（未加密）连接；请评估必要性并考虑关闭',
  'java.android.best-practice.nsc-allows-user-ca-certs':
    '网络安全配置允许信任用户安装的 CA；请评估必要性并考虑关闭',
  'java.android.best-practice.nsc-allows-user-ca-certs-for-domain':
    '网络安全配置允许对域名 $DOMAIN 信任用户安装的 CA；请评估必要性并考虑关闭',
  'java.android.best-practice.nsc-pinning-without-backup':
    '应用启用了 TLS 公钥固定但未配置备用密钥；紧急更换 TLS 密钥或 CA 时可能导致连接中断，建议至少增加一个备用 pin',
  'java.android.best-practice.nsc-pinning-without-expiration':
    '应用启用了 TLS 公钥固定但未设置过期时间；证书过期或更换后可能导致连接中断，建议设置过期时间',
  'java.android.security.exported_activity':
    '应用导出了 Activity，设备上任意应用都可以启动它，可能危及应用或其数据的完整性；请确保导出的 Activity 不具备特权访问能力',

  // AWS Lambda
  'java.aws-lambda.security.tainted-sql-string':
    '检测到使用用户输入手动构造 SQL 字符串，可能导致 SQL 注入；请改用参数化查询或安全的 ORM',
  'java.aws-lambda.security.tainted-sqli':
    '检测到受 $EVENT 对象污染的 SQL 语句，若变量未正确净化可能导致 SQL 注入；请使用参数化查询或正确净化用户输入',

  // JWT
  'java.java-jwt.security.audit.java-jwt-decode-without-verify':
    '检测到未验证就解码 JWT 令牌；使用前必须验证签名，否则攻击者可伪造任意声明，请先调用 .verify()',
  'java.java-jwt.security.java-jwt-hardcoded-secret':
    '检测到硬编码凭据；不建议将凭据存放在源代码中，请使用环境变量或安全密钥库/HSM 管理凭据',
  'java.java-jwt.security.java-jwt-none-alg':
    '检测到 JWT 使用 none 算法；该算法假定令牌完整性已验证，攻击者可伪造令牌，请改用 HS256 等安全算法',
  'java.jjwt.security.jjwt-none-alg':
    '检测到 JWT 使用 none 算法；该算法假定令牌完整性已验证，攻击者可伪造令牌，请改用 HS256 等安全算法',

  // JAX-RS
  'java.jax-rs.security.default-resteasy-provider-abuse':
    '未配置 @Consumes 注解的 REST 端点可能被攻击者利用 SerializableProvider 发送恶意序列化请求，导致任意代码执行；请添加 @Consumes 注解',
  'java.jax-rs.security.insecure-resteasy-deserialization':
    'REST 端点使用通配符 mediaType，攻击者可能利用 SerializableProvider 发送恶意载荷，在调用 $Y.getObject 时导致任意代码执行；请限制 @Consumes 类型',
  'java.jax-rs.security.jax-rs-path-traversal':
    '检测到潜在路径遍历；攻击者可通过 ../ 控制文件位置，请净化用户输入的文件路径，或使用 FilenameUtils.getName 等方法只取文件名',

  // JBoss / Seam
  'java.jboss.security.find-sql-string-concatenation':
    '在 $METHOD 中，$X 被用于通过字符串拼接构造 SQL 查询',
  'java.jboss.security.seam-log-injection':
    'Seam 日志 API 支持表达式语言，表达式包含动态值时可能被注入并导致意外代码执行；请校验值的来源',

  // Java language correctness
  'java.lang.correctness.assignment-comparison':
    '$X 的值被忽略，并被用于条件判断',
  'java.lang.correctness.eqeq':
    '$X == $X 或 $X != $X 恒为真（浮点数或双精度数除外）；判断非数请使用 Double.isNaN($X)',
  'java.lang.correctness.hardcoded-conditional':
    '该 if 语句的行为始终相同，因此没有必要',
  'java.lang.correctness.no-string-eqeq':
    '字符串不应使用 == 比较（这是引用比较）；请改用 .equals()',

  // Java language security
  'java.lang.security.audit.anonymous-ldap-bind':
    '检测到匿名 LDAP 绑定；匿名用户可执行 LDAP 语句，建议启用 LDAP 认证',
  'java.lang.security.audit.bad-hexa-conversion':
    'Integer.toHexString() 逐字节读取时会去掉前导零，削弱哈希强度并增加碰撞；请改用 String.format("%02X", ...)',
  'java.lang.security.audit.blowfish-insufficient-key-size':
    'Blowfish 密钥长度小于 128 位不安全；请使用 128 位及以上，或改用 AES',
  'java.lang.security.audit.cbc-padding-oracle':
    '使用 CBC 与 PKCS5Padding 易受填充预言攻击，且 CBC 不提供完整性校验；请改用 AES/GCM/NoPadding',
  'java.lang.security.audit.command-injection-formatted-runtime-call':
    '检测到格式化或拼接字符串作为 java.lang.Runtime 调用的输入；若变量受用户控制可能导致命令注入，请确保变量不可控或已充分净化',
  'java.lang.security.audit.command-injection-process-builder':
    '检测到格式化或拼接字符串作为 ProcessBuilder 调用的输入；若变量受用户控制可能导致命令注入，请确保变量不可控或已充分净化',
  'java.lang.security.audit.cookie-missing-httponly':
    '检测到 Cookie 未设置 HttpOnly 标志；请调用 cookie.setHttpOnly(true) 设置，防止客户端脚本读取 Cookie',
  'java.lang.security.audit.cookie-missing-secure-flag':
    '检测到 Cookie 未设置 secure 标志；请调用 $COOKIE.setSecure(true)，防止 Cookie 通过 HTTP 等不安全通道传输',
  'java.lang.security.audit.crlf-injection-logs':
    '不可信来源的数据写入日志时若未正确中和，攻击者可伪造日志记录或注入恶意内容',
  'java.lang.security.audit.crypto.des-is-deprecated':
    'DES 已被弃用，推荐使用 AES，请升级到 AES',
  'java.lang.security.audit.crypto.desede-is-deprecated':
    'Triple DES（3DES 或 DESede）已被弃用，推荐使用 AES，请升级到 AES',
  'java.lang.security.audit.crypto.ecb-cipher':
    '检测到 ECB 模式加密；相同输入会产生相同输出，攻击者可截获并重放数据，且 ECB 不提供完整性校验',
  'java.lang.security.audit.crypto.gcm-detection':
    '检测到使用 GCM，请检查 IV/nonce 未被重用；IV 应随机且唯一',
  'java.lang.security.audit.crypto.gcm-nonce-reuse':
    'GCM 的 IV/nonce 被重用，加密可能完全失效',
  'java.lang.security.audit.crypto.no-null-cipher':
    '检测到 NullCipher，它不加密任何内容，密文与明文相同；请使用安全有效的加密算法',
  'java.lang.security.audit.crypto.no-static-initialization-vector':
    '块密码的初始化向量（IV）应每次随机生成；静态 IV 会使相同明文产生相同密文，削弱加密强度',
  'java.lang.security.audit.crypto.rsa-no-padding':
    '使用未填充 OAEP 模式的 RSA 会削弱加密强度',
  'java.lang.security.audit.crypto.ssl.avoid-implementing-custom-digests':
    '加密算法难以正确实现，自定义消息摘要可能引入安全问题；请使用标准摘要算法，如 MessageDigest.getInstance("SHA256")',
  'java.lang.security.audit.crypto.ssl.defaulthttpclient-is-deprecated':
    'DefaultHttpClient 已弃用，且不支持 TLS 1.2 连接，存在安全风险；请改用 HttpClientBuilder',
  'java.lang.security.audit.crypto.ssl.insecure-hostname-verifier':
    '检测到不安全的 HostnameVerifier 实现，会接受任意主机名的 SSL 证书，可能导致中间人攻击',
  'java.lang.security.audit.crypto.ssl.insecure-trust-manager':
    '检测到空的信任管理器实现，会接受任意证书，可能导致中间人攻击；请使用 KeyStore 和 TrustManagerFactory',
  'java.lang.security.audit.crypto.unencrypted-socket':
    '检测到未加密的 Java socket，流量可能被网络攻击者窃听；请改用 SSLSocket',
  'java.lang.security.audit.crypto.use-of-aes-ecb':
    '检测到使用 ECB 模式的 AES；ECB 不提供消息机密性，语义上不安全；请改用 AES/CBC/PKCS7PADDING 等安全算法',
  'java.lang.security.audit.crypto.use-of-blowfish':
    '检测到使用 Blowfish；其 64 位分组长度易受生日攻击，请改用 AES/CBC/PKCS7PADDING',
  'java.lang.security.audit.crypto.use-of-default-aes':
    '检测到未指定模式的 AES，默认使用 ECB 模式，不提供消息机密性；请显式指定 AES/CBC/PKCS7PADDING 等安全模式',
  'java.lang.security.audit.crypto.use-of-md5':
    '检测到不安全的 MD5 哈希算法；MD5 不抗碰撞，不适合作为密码学签名，请改用 HMAC',
  'java.lang.security.audit.crypto.use-of-md5-digest-utils':
    '检测到不安全的 MD5 哈希算法；MD5 不抗碰撞，不适合作为密码学签名，请改用 HMAC',
  'java.lang.security.audit.crypto.use-of-rc2':
    '检测到使用 RC2；RC2 易受相关密钥攻击，请改用 AES/CBC/PKCS7PADDING',
  'java.lang.security.audit.crypto.use-of-rc4':
    '检测到使用 RC4；RC4 易受多种攻击（包括流密码攻击和比特翻转攻击），请改用 AES/CBC/PKCS7PADDING',
  'java.lang.security.audit.crypto.use-of-sha1':
    '检测到不安全的 SHA1 哈希算法；SHA1 不抗碰撞，不适合作为密码学签名；密码哈希请用 PBKDF2，其他用途请用 SHA256 或 SHA512',
  'java.lang.security.audit.crypto.use-of-sha224':
    '代码使用 224 位哈希函数，部分安全策略已弃用或禁止；建议升级到 SHA-384 或更强算法',
  'java.lang.security.audit.crypto.use-of-weak-rsa-key':
    'RSA 密钥应至少为 3072 位，2048 位仅适用于旧系统兼容；请规划迁移到 ML-KEM（密钥交换）或 ML-DSA（签名）等后量子算法',
  'java.lang.security.audit.crypto.weak-random':
    '检测到使用 Math.random() 或 java.util.Random()，它们不是密码学安全的随机数生成器；生成密码或令牌请使用 java.security.SecureRandom',
  'java.lang.security.audit.dangerous-groovy-shell':
    'Groovy 表达式中包含动态值；请校验值的来源，避免未过滤数据进入危险的代码求值',
  'java.lang.security.audit.el-injection':
    'EL 表达式中包含动态值；请校验值的来源，避免未过滤数据进入危险的代码求值',
  'java.lang.security.audit.formatted-sql-string':
    '检测到 SQL 语句中使用格式化字符串，若变量未正确净化可能导致 SQL 注入；请改用 PreparedStatement',
  'java.lang.security.audit.http-response-splitting':
    '较旧的 Java 应用服务器易受 HTTP 响应拆分影响，当请求可注入 CRLF 字符时可能发生；建议自行测试确认环境不受影响',
  'java.lang.security.audit.insecure-smtp-connection':
    '检测到不安全的 SMTP 连接，会信任任意 SSL 证书；请设置 email.setSSLCheckServerIdentity(true) 启用证书校验',
  'java.lang.security.audit.java-reverse-shell':
    'Semgrep 发现潜在的反向 shell 行为',
  'java.lang.security.audit.jdbc-sql-formatted-string':
    '检测到可能的 JDBC 注入；请使用 queryForObject 的参数化查询功能，而不是拼接或格式化字符串',
  'java.lang.security.audit.ldap-entry-poisoning':
    '返回对象的 LDAP 搜索会让攻击者控制 LDAP 响应，可能导致远程代码执行',
  'java.lang.security.audit.ldap-injection':
    '检测到非恒定数据传入 LDAP 查询，若受外部用户控制则可能导致 LDAP 注入；请确保数据不可控或正确净化',
  'java.lang.security.audit.md5-used-as-password':
    'MD5 似乎被用作密码哈希；MD5 容易被攻击者快速破解，请使用 PBKDF2 或 bcrypt 等合适的密码哈希函数',
  'java.lang.security.audit.object-deserialization':
    '检测到使用 ObjectInputStream 反序列化对象；反序列化整个 Java 对象很危险，请确保对象不受用户控制，或使用 HMAC 签名数据流',
  'java.lang.security.audit.ognl-injection':
    'OGNL 表达式中包含动态值；请校验值的来源，避免未过滤数据进入危险的代码求值',
  'java.lang.security.audit.overly-permissive-file-permission':
    '检测到过于宽松的文件权限（读、写、执行）；请遵循最小权限原则，只授予用户必要的权限',
  'java.lang.security.audit.permissive-cors':
    '宽松的 CORS 策略允许恶意应用与受害应用进行不当通信，可能导致欺骗、数据窃取、中继等攻击',
  'java.lang.security.audit.script-engine-injection':
    '检测到通过 ScriptEngine 的潜在代码注入；请确保用户可控数据不能进入 .eval()',
  'java.lang.security.audit.sqli.hibernate-sqli':
    '检测到 SQL 语句中使用格式化字符串，若变量未正确净化可能导致 SQL 注入；请改用 PreparedStatement',
  'java.lang.security.audit.sqli.jdbc-sqli':
    '检测到 SQL 语句中使用格式化字符串，若变量未正确净化可能导致 SQL 注入；请改用 PreparedStatement',
  'java.lang.security.audit.sqli.jdo-sqli':
    '检测到 SQL 语句中使用格式化字符串，若变量未正确净化可能导致 SQL 注入；请改用 PreparedStatement',
  'java.lang.security.audit.sqli.jpa-sqli':
    '检测到 SQL 语句中使用格式化字符串，若变量未正确净化可能导致 SQL 注入；请改用 PreparedStatement',
  'java.lang.security.audit.sqli.tainted-sql-from-http-request':
    '检测到来自 HTTPServletRequest 的输入进入 SQL 语句，若未正确净化可能导致 SQL 注入；请使用参数化查询或净化用户输入',
  'java.lang.security.audit.sqli.turbine-sqli':
    '检测到 SQL 语句中使用格式化字符串，若变量未正确净化可能导致 SQL 注入；请改用 PreparedStatement',
  'java.lang.security.audit.sqli.vertx-sqli':
    '检测到 SQL 语句中使用格式化字符串，若变量未正确净化可能导致 SQL 注入；请改用 PreparedStatement',
  'java.lang.security.audit.tainted-cmd-from-http-request':
    '检测到来自 HTTPServletRequest 的输入进入 ProcessBuilder 或 exec 命令，若未正确净化可能导致命令注入；请避免将用户输入传给系统命令，或使用白名单限制取值',
  'java.lang.security.audit.tainted-env-from-http-request':
    '检测到来自 HTTPServletRequest 的输入进入 exec 命令的环境变量；请改用接收字符串数组参数的重载方法，如 exec({"command", "arg1", "arg2"})',
  'java.lang.security.audit.tainted-ldapi-from-http-request':
    '检测到来自 HTTPServletRequest 的输入进入 LDAP 查询，若未正确净化可能导致 LDAP 注入；请确保数据不可控或正确净化',
  'java.lang.security.audit.tainted-session-from-http-request':
    '检测到来自 HTTPServletRequest 的输入进入 session 操作（如 setAttribute），可能导致会话参数被注入恶意内容；请在传入前充分净化用户输入',
  'java.lang.security.audit.tainted-xpath-from-http-request':
    '检测到来自 HTTPServletRequest 的输入进入 XPath 表达式，若未正确净化可能导致 XPath 注入并越权访问 XML 敏感信息；请净化输入或使用参数化 XPath',
  'java.lang.security.audit.unsafe-reflection':
    '若攻击者可提供用于决定实例化类或调用方法的值，可能构造非预期的控制流，从而绕过认证或访问控制检查，或使应用行为异常',
  'java.lang.security.audit.unvalidated-redirect':
    '应用重定向到未经验证的用户提供 URL，可能将用户引导至恶意位置；请使用白名单校验 URL',
  'java.lang.security.audit.url-rewriting':
    'URL 重写存在较大安全风险，因为会话 ID 会出现在 URL 中，容易被第三方看到',
  'java.lang.security.audit.weak-ssl-context':
    '检测到不安全的 SSL 上下文；TLS 1.0、1.1 及所有 SSL 版本均被视为弱加密并已弃用，请使用 SSLContext.getInstance("TLSv1.3")',
  'java.lang.security.audit.xml-decoder':
    '不应使用 XMLDecoder 解析不可信数据，反序列化用户输入可能导致任意代码执行；请禁用外部实体并使用安全替代方案',
  'java.lang.security.audit.xss.jsf.autoescape-disabled':
    '检测到禁用 HTML 转义的组件，若外部数据可达则存在跨站脚本（XSS）漏洞；请确保外部数据不可达，或移除 escape=false',
  'java.lang.security.audit.xss.jsp.no-scriptlets':
    '检测到 JSP scriptlet；scriptlet 难以安全使用，建议迁移到 JSF，或使用带 escapeXml 函数的 EL 表达式',
  'java.lang.security.audit.xss.jsp.use-escapexml':
    '检测到未转义输出的 EL 表达式，若表达式数据受外部控制则存在 XSS 漏洞；请使用 JSTL 的 escapeXml 函数',
  'java.lang.security.audit.xss.jsp.use-jstl-escaping':
    '检测到标签中未转义输出的 EL 表达式，若数据受外部控制则存在 XSS 漏洞；请使用 JSTL 的 out 标签对该表达式进行转义',
  'java.lang.security.audit.xss.no-direct-response-writer':
    '检测到可能来自用户输入的请求直接写入 OutputStream 或 Writer，绕过视图或模板环境的 HTML 转义，可能导致 XSS；请使用自动转义的视图技术',
  'java.lang.security.audit.xssrequestwrapper-is-insecure':
    '检测到使用 dzone 的 XSSRequestWrapper 实现；其 XSS 过滤不安全，可被攻击者绕过，建议使用自动转义的视图或模板',
  'java.lang.security.audit.xxe.documentbuilderfactory-disallow-doctype-decl-false':
    '$DBFACTORY 启用了 DOCTYPE 声明且未禁止外部实体声明，易受 XML 外部实体（XXE）攻击；请将 http://apache.org/xml/features/disallow-doctype-decl 设为 true，或将外部实体相关特性设为 false',
  'java.lang.security.audit.xxe.documentbuilderfactory-disallow-doctype-decl-missing':
    'DocumentBuilderFactory 启用了 DOCTYPE 声明，易受 XML 外部实体（XXE）攻击；请禁用 disallow-doctype-decl 特性，或将外部实体相关特性设为 false',
  'java.lang.security.audit.xxe.documentbuilderfactory-external-general-entities-true':
    '$DBFACTORY 允许外部实体，易受 XXE 攻击；请将 http://xml.org/sax/features/external-general-entities 设为 false',
  'java.lang.security.audit.xxe.documentbuilderfactory-external-parameter-entities-true':
    '$DBFACTORY 允许外部参数实体，易受 XXE 攻击；请将 http://xml.org/sax/features/external-parameter-entities 设为 false',
  'java.lang.security.audit.xxe.saxparserfactory-disallow-doctype-decl-missing':
    'SAXParserFactory 启用了 DOCTYPE 声明，易受 XXE 攻击；请禁用 disallow-doctype-decl 特性，或将外部实体相关特性设为 false',
  'java.lang.security.audit.xxe.transformerfactory-dtds-not-disabled':
    'TransformerFactory 启用了 DOCTYPE 声明，易受 XXE 攻击；请将 accessExternalDTD 和 accessExternalStylesheet 属性设为 ""',
  'java.lang.security.do-privileged-use':
    '将代码标记为特权代码会临时扩大访问权限，请谨慎使用并尽量缩小特权代码范围',
  'java.lang.security.httpservlet-path-traversal':
    '检测到潜在路径遍历；攻击者可通过 ../ 控制文件位置，请净化用户输入的文件路径，或使用 FilenameUtils.getName 等方法只取文件名',
  'java.lang.security.insecure-jms-deserialization':
    'JMS ObjectMessage 反序列化不受信任数据可能导致安全漏洞，远程攻击者可构造 ObjectMessage 执行任意代码；请确保消息来源可信或使用安全序列化方案',
  'java.lang.security.jackson-unsafe-deserialization':
    '使用 Jackson 开启默认类型（default typing）可能被攻击者通过可控的 $JSON 构造恶意 JSON 触发不安全反序列化，导致远程代码执行；请避免开启默认类型，并避免用 Object 等危险类型声明成员变量',
  'java.lang.security.java-pattern-from-string-parameter':
    '正则表达式直接来自 String 方法参数，若参数受用户控制且未校验，可能导致正则表达式拒绝服务（ReDoS）；请确保对输入进行校验',
  'java.lang.security.servletresponse-writer-xss':
    '检测到 HttpServletResponse writer 中变量 $VAR 存在跨站脚本（XSS）；用户输入直接从 HttpServletRequest 进入输出，请使用 org.owasp.encoder.Encode.forHtml($VAR) 进行编码',
  'java.lang.security.use-snakeyaml-constructor':
    '使用了无参的 SnakeYAML org.yaml.snakeyaml.Yaml() 构造器，易受反序列化攻击；请改用带 SafeConstructor 或自定义 Constructor 的单参数构造器',
  'java.lang.security.xmlinputfactory-external-entities-enabled':
    'XMLInputFactory 启用了外部实体，易受 XXE 攻击；请将 javax.xml.stream.isSupportingExternalEntities 设为 false',
  'java.lang.security.xmlinputfactory-possible-xxe':
    'XMLInputFactory 未显式禁用外部实体，可能存在 XXE 漏洞；请将 javax.xml.stream.isSupportingExternalEntities 设为 false',

  // MongoDB
  'java.mongodb.security.injection.audit.mongodb-nosqli':
    '检测到通过 where 操作符向 NoSQL 查询传入非恒定数据，若受外部用户控制则可能导致 NoSQL 注入；请确保数据不可控或正确净化，最好避免使用 where 操作符',

  // RMI
  'java.rmi.security.server-dangerous-class-deserialization':
    '在 Java RMI 中使用非原始类型可能造成不安全反序列化漏洞，对象可被攻击者操纵以执行代码；请改用整数 ID 查找对象，或考虑 JSON 等序列化方案',
  'java.rmi.security.server-dangerous-object-deserialization':
    '在 Java RMI 中使用任意对象（$PARAMTYPE $PARAM）存在不安全反序列化漏洞，对象可被攻击者操纵以执行代码；请改用整数 ID 查找对象，或考虑 JSON 等替代方案',

  // Servlets
  'java.servlets.security.cookie-issecure-false':
    '默认会话中间件配置未将 setSecure 设为 true；请启用以确保 Cookie 仅通过 HTTPS 发送，防止 XSS 攻击',
  'java.servlets.security.cookie-setSecure':
    '默认会话中间件配置未将 setSecure 设为 true；请启用以确保 Cookie 仅通过 HTTPS 发送，防止 XSS 攻击',
  'java.servlets.security.security-constraint-http-method':
    '使用 http-method 指定安全约束适用的 HTTP 方法，若使用未列出的方法可能绕过约束；请改用 http-method-omission 反向定义',

  // Spring
  'java.spring.security.audit.spel-injection':
    'Spring 表达式中包含动态值；请校验值的来源，避免未过滤数据进入危险的代码求值',
  'java.spring.security.audit.spring-actuator-dangerous-endpoints-enabled':
    'Spring Boot Actuator 启用了端点 "$...ACTUATORS"；根据具体端点可能带来显著安全风险，请确认是否有必要并做好安全保护',
  'java.spring.security.audit.spring-actuator-dangerous-endpoints-enabled-yaml':
    'Spring Boot Actuator 启用了端点 "$ACTUATOR"；根据具体端点可能带来显著安全风险，请确认是否有必要并做好安全保护',
  'java.spring.security.audit.spring-actuator-fully-enabled':
    'Spring Boot Actuator 完全启用，暴露 /actuator/env、/actuator/logfile、/actuator/heapdump 等敏感端点；若未启用 Spring Security 或其他保护，这些功能可在无认证情况下访问，存在严重安全风险',
  'java.spring.security.audit.spring-actuator-fully-enabled-yaml':
    'Spring Boot Actuator 完全启用，暴露 /actuator/env、/actuator/logfile、/actuator/heapdump 等敏感端点；若未启用 Spring Security 或其他保护，这些功能可在无认证情况下访问，存在严重安全风险',
  'java.spring.security.audit.spring-csrf-disabled':
    '该配置禁用了 CSRF 保护，存在安全风险',
  'java.spring.security.audit.spring-jsp-eval':
    'Spring 表达式中包含动态值；请校验值的来源，避免未过滤数据进入危险的代码求值',
  'java.spring.security.audit.spring-sqli':
    '检测到公共方法参数中的字符串参数进入原生 SQL 语句，若未正确净化可能导致 SQL 注入；请改用 PreparedStatement',
  'java.spring.security.audit.spring-unvalidated-redirect':
    '应用将用户重定向到未经验证的用户提供 URL，可能将用户引导至恶意位置',
  'java.spring.security.injection.tainted-file-path':
    '检测到用户输入控制文件路径；攻击者可通过 ../ 控制文件位置，请净化用户输入的文件路径，或使用 FilenameUtils.getName 等方法只取文件名',
  'java.spring.security.injection.tainted-html-string':
    '检测到用户输入进入手动拼接的 HTML 字符串，可能绕过安全渲染并导致 XSS；请检查 HTML 是否安全渲染，必要时使用 OWASP ESAPI 编码器',
  'java.spring.security.injection.tainted-sql-string':
    '用户数据进入手动拼接的 SQL 字符串，可能导致 SQL 注入；请使用 PreparedStatement 或安全的 ORM',
  'java.spring.security.injection.tainted-system-command':
    '检测到用户输入进入执行系统命令的方法，可能导致命令注入并让攻击者在服务器上执行任意命令；请使用 ProcessBuilder 分离参数，并对命令做硬编码或白名单限制',
  'java.spring.security.injection.tainted-url-host':
    '用户数据进入手动构造 URL 的主机部分，可能导致服务端请求伪造（SSRF）或向攻击者服务器泄露敏感数据；请禁止任意主机，使用主机白名单或硬编码正确主机',
  'java.spring.security.unrestricted-request-mapping':
    '检测到使用 RequestMapping 但未指定 HTTP 方法的注解；未指定方法时默认允许所有 HTTP 方法，可能使改变状态的方法受到 CSRF 攻击；请添加 method 字段指定 HTTP 方法',
}

const RULE_ID_PREFIXES = ['vendor.semgrep-rules.', 'rules.']

function normalizeRuleId(ruleId: string): string {
  let normalized = ruleId.trim()
  let changed = true
  while (changed) {
    changed = false
    for (const prefix of RULE_ID_PREFIXES) {
      if (normalized.startsWith(prefix)) {
        normalized = normalized.slice(prefix.length)
        changed = true
      }
    }
  }
  return normalized
}

/** Return the Chinese description of a rule, falling back to the original message. */
export function localizeRuleMessage(ruleId: string | null | undefined, message: string): string {
  if (!ruleId) return message
  return RULE_MESSAGE_ZH[normalizeRuleId(ruleId)] ?? RULE_MESSAGE_ZH[ruleId.trim()] ?? message
}
